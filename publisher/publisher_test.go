package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"bunnyui/publisher/internal/tailnet"
	"tailscale.com/client/local"
)

const patience = 40 * time.Second

func TestMain(m *testing.M) {
	prepareLibrary()
	os.Exit(m.Run())
}

// bench is a publisher with a fictional tailnet, a keeper, and a session service that echoes.
type bench struct {
	t       *testing.T
	tailnet *tailnet.Tailnet
	sockets string
	state   stateDir
	control net.Listener

	mu       sync.Mutex
	conn     net.Conn
	reports  map[string]nameReport
	web      webReport
	arrived  int
	headers  []string
	sessions int
	stopRun  context.CancelFunc
	finished chan struct{}
	log      bytes.Buffer
	signIn   time.Duration
	rename   time.Duration
	failPath atomic.Value
}

func newBench(t *testing.T) *bench {
	t.Helper()
	t.Parallel()
	simulated, err := tailnet.Start("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(simulated.Close)
	// A socket path has a limit of about 100 characters.
	sockets, err := os.MkdirTemp("", "pub-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(sockets) })
	b := &bench{t: t, tailnet: simulated, sockets: sockets, state: stateDir(t.TempDir())}
	b.openKeeper()
	apps, err := net.Listen("unix", filepath.Join(sockets, "apps.sock"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { apps.Close() })
	go b.echo(apps)
	b.start()
	t.Cleanup(b.stop)
	return b
}

func (b *bench) openKeeper() {
	control, err := net.Listen("unix", filepath.Join(b.sockets, "control.sock"))
	if err != nil {
		b.t.Fatal(err)
	}
	b.control = control
	b.t.Cleanup(func() { control.Close() })
	go func() {
		for {
			conn, err := control.Accept()
			if err != nil {
				return
			}
			b.mu.Lock()
			b.conn, b.reports = conn, map[string]nameReport{}
			b.mu.Unlock()
			go b.read(conn)
		}
	}()
}

func (b *bench) read(conn net.Conn) {
	lines := bufio.NewScanner(conn)
	for lines.Scan() {
		var got reports
		if json.Unmarshal(lines.Bytes(), &got) != nil {
			return
		}
		b.mu.Lock()
		b.arrived++
		b.reports = map[string]nameReport{}
		for _, report := range got.Names {
			b.reports[report.ID] = report
		}
		b.web = webReport{}
		if got.Web != nil {
			b.web = *got.Web
		}
		b.mu.Unlock()
	}
}

// echo is the session service. It remembers each header, and returns what the app sends.
func (b *bench) echo(apps net.Listener) {
	for {
		conn, err := apps.Accept()
		if err != nil {
			return
		}
		go func() {
			defer conn.Close()
			start := make([]byte, 16)
			if _, err := io.ReadFull(conn, start); err != nil {
				return
			}
			body := make([]byte, int(start[14])<<8|int(start[15]))
			if _, err := io.ReadFull(conn, body); err != nil {
				return
			}
			b.mu.Lock()
			b.headers = append(b.headers, string(start)+string(body))
			b.sessions++
			b.mu.Unlock()
			io.Copy(conn, conn)
			b.mu.Lock()
			b.sessions--
			b.mu.Unlock()
		}()
	}
}

type faultTransport struct {
	*http.Transport
	failPath *atomic.Value
}

func (f faultTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if f.failPath.Load() == r.URL.Path {
		return nil, errors.New("no answer")
	}
	return f.Transport.RoundTrip(r)
}

func (b *bench) start() {
	b.t.Helper()
	lock, err := b.state.lock()
	if err != nil {
		b.t.Fatal(err)
	}
	p, err := newPublisher(b.state, options{
		wrapClient: func(c *local.Client) *local.Client {
			return &local.Client{Transport: faultTransport{&http.Transport{DialContext: c.Dial}, &b.failPath}}
		},
		controlPath: filepath.Join(b.sockets, "control.sock"),
		appsPath:    filepath.Join(b.sockets, "apps.sock"),
		pagePath:    filepath.Join(b.sockets, "web.sock"),
		controlURL:  b.tailnet.URL(),
		certificate: simulatedCertificates(b.tailnet.URL()),
		signInTime:  b.signIn,
		renameTime:  b.rename,
		log: func(event string, values ...string) {
			b.mu.Lock()
			defer b.mu.Unlock()
			b.log.WriteString(event + " " + strings.Join(values, " ") + "\n")
		},
	})
	if err != nil {
		b.t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	b.stopRun, b.finished = cancel, make(chan struct{})
	go func() {
		defer close(b.finished)
		defer lock.Close()
		p.run(ctx)
	}()
}

func (b *bench) stop() {
	b.stopRun()
	<-b.finished
	b.mu.Lock()
	b.conn = nil
	b.mu.Unlock()
}

func (b *bench) until(what string, met func() bool) {
	b.t.Helper()
	for end := time.Now().Add(patience); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		if met() {
			return
		}
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.t.Fatalf("never happened: %s\nreports: %+v %+v\nlog:\n%s", what, b.reports, b.web, b.log.String())
}

func (b *bench) send(value map[string]any) {
	b.t.Helper()
	b.until("a publisher connects", func() bool {
		b.mu.Lock()
		defer b.mu.Unlock()
		return b.conn != nil
	})
	raw, _ := json.Marshal(value)
	b.mu.Lock()
	defer b.mu.Unlock()
	if _, err := b.conn.Write(append(raw, '\n')); err != nil {
		b.t.Fatal(err)
	}
}

func (b *bench) plan(epoch string, names ...wantedName) {
	b.t.Helper()
	b.send(map[string]any{"plan": plan{Epoch: epoch, Names: append([]wantedName{}, names...)}})
}

func (b *bench) key(id string, revision int64, key string) {
	b.t.Helper()
	b.send(map[string]any{"key": joinKey{ID: id, Revision: revision, Key: key}})
}

func (b *bench) report(id string) nameReport {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.reports[id]
}

func (b *bench) sees(id, what string, met func(nameReport) bool) nameReport {
	b.t.Helper()
	b.until(id+" "+what, func() bool { return met(b.report(id)) })
	return b.report(id)
}

func listening(r nameReport) bool { return r.State == stateConnected && r.Listening }

func (b *bench) needsKey(id, state string, revision int64) nameReport {
	b.t.Helper()
	return b.sees(id, "needs a key and is "+state, func(r nameReport) bool {
		return r.NeedsKey && r.State == state && r.Revision == revision && !r.Listening
	})
}

// published brings names to life. Each ID is also the label.
func (b *bench) published(names ...string) {
	b.t.Helper()
	wanted := make([]wantedName, 0, len(names))
	for _, name := range names {
		wanted = append(wanted, open(name, 1))
	}
	b.plan("db", wanted...)
	for _, name := range names {
		b.needsKey(name, stateWaiting, 1)
		b.key(name, 1, b.tailnet.Key())
	}
	for _, name := range names {
		b.sees(name, "listens", listening)
	}
}

func open(id string, revision int64) wantedName {
	return wantedName{ID: id, Revision: revision, Label: id, State: wantOpen}
}

func with(name wantedName, state string) wantedName {
	name.State = state
	return name
}

func (b *bench) dial(phone, name string) (net.Conn, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	conn, err := b.tailnet.Dial(ctx, phone, name, "4403")
	if err == nil {
		b.t.Cleanup(func() { conn.Close() })
	}
	return conn, err
}

// connect tries again as an app does. Soon after a new sign-in, two devices can need longer than
// one try to find each other.
func (b *bench) connect(phone, name string) net.Conn {
	b.t.Helper()
	conn, err := b.dial(phone, name)
	for end := time.Now().Add(patience); errors.Is(err, context.DeadlineExceeded) && time.Now().Before(end); {
		conn, err = b.dial(phone, name)
	}
	if err != nil {
		b.t.Fatalf("%s to %s: %v", phone, name, err)
	}
	b.echoes(conn)
	return conn
}

func (b *bench) echoes(conn net.Conn) {
	b.t.Helper()
	conn.SetDeadline(time.Now().Add(patience))
	if _, err := conn.Write([]byte("hello")); err != nil {
		b.t.Fatal(err)
	}
	got := make([]byte, 5)
	if _, err := io.ReadFull(conn, got); err != nil || string(got) != "hello" {
		b.t.Fatalf("no echo: %q %v", got, err)
	}
}

func ended(conn net.Conn) bool {
	conn.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, err := conn.Read(make([]byte, 1))
	var late net.Error
	return err != nil && (!errors.As(err, &late) || !late.Timeout())
}

func TestTwoNamesLeadToTheirOwnPublicationAndReturnWithoutAKey(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge", "ht-valley")
	first := b.report("ht-ridge")
	if first.FullName != "ht-ridge."+tailnet.Domain || first.DeviceID == "" || first.NeedsKey {
		t.Fatalf("unexpected report: %+v", first)
	}
	b.connect("phone", "ht-ridge")
	b.connect("tablet", "ht-ridge")
	b.connect("phone", "ht-valley")

	b.mu.Lock()
	headers := b.headers
	b.mu.Unlock()
	phone, tablet := b.tailnet.Address("phone"), b.tailnet.Address("tablet")
	if phone == tablet {
		t.Fatal("the phones share an address")
	}
	for i, want := range []struct{ address, id string }{{phone, "ht-ridge"}, {tablet, "ht-ridge"}, {phone, "ht-valley"}} {
		address := net.IP(headers[i][16:20]).String()
		if address != want.address || !strings.HasSuffix(headers[i], want.id) {
			t.Fatalf("header %d names %s and %q", i, address, headers[i][28:])
		}
	}

	b.stop()
	b.start()
	b.plan("db", open("ht-ridge", 1), open("ht-valley", 1))
	again := b.sees("ht-ridge", "returns", listening)
	b.sees("ht-valley", "returns", listening)
	if again.DeviceID != first.DeviceID {
		t.Fatal("the name returned as another device")
	}
	b.connect("phone", "ht-ridge")
	if got := len(b.tailnet.Devices()); got != 2 {
		t.Fatalf("%d devices", got)
	}
}

func TestAKeyIsAcknowledgedOnlyAfterItsAttemptIsSaved(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "name")
	if err := os.WriteFile(dir, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	wanted := open("ht-ridge", 1)
	n := &name{
		id: wanted.ID, dir: dir, wanted: wanted, epoch: "db", inPlan: true,
		key: "fictional", changed: func() {}, options: options{log: func(string, ...string) {}},
	}
	n.step()
	report, known := n.current()
	if !known || report.Code != "state_not_writable" || report.KeyReceived != "" {
		t.Fatalf("acknowledgement while the state directory was unavailable: %+v", report)
	}
	if err := os.Remove(dir); err != nil {
		t.Fatal(err)
	}
	n.step()
	report, known = n.current()
	stored, err := readRemembered(dir)
	if err != nil || !known || report.KeyReceived != "db" || stored.KeyRevision != wanted.Revision {
		t.Fatalf("acknowledgement after the state directory recovered: %+v, %+v, %v", report, stored, err)
	}
}

func TestAKeyThatTailscaleRefusesIsNotTriedAgain(t *testing.T) {
	b := newBench(t)
	b.plan("db", open("ht-ridge", 1))
	b.needsKey("ht-ridge", stateWaiting, 1)
	b.key("ht-ridge", 1, "tskey-auth-unknown")
	b.sees("ht-ridge", "refuses the key", func(r nameReport) bool {
		return r.Code == "key_not_accepted" && r.NeedsKey && r.State == stateWaiting
	})
	b.stop()
	b.start()
	b.plan("db", open("ht-ridge", 1))
	b.sees("ht-ridge", "remembers the refused key", func(r nameReport) bool {
		return r.Code == "key_not_accepted" && r.KeyReceived == "db" && r.Revision == 1
	})
	b.key("ht-ridge", 1, b.tailnet.Key())
	b.plan("db", open("ht-ridge", 2))
	if got := b.needsKey("ht-ridge", stateWaiting, 2); got.Code != "" {
		t.Fatalf("the old failure stayed: %+v", got)
	}
	// A key for the revision before this one must change nothing.
	b.key("ht-ridge", 1, b.tailnet.Key())
	time.Sleep(time.Second)
	b.needsKey("ht-ridge", stateWaiting, 2)
	b.key("ht-ridge", 2, b.tailnet.Key())
	b.sees("ht-ridge", "listens", listening)
	if strings.Contains(b.log.String(), "tskey") {
		t.Fatal("a key is in the log")
	}
}

func TestATakenNameStaysClosedUntilItIsRight(t *testing.T) {
	b := newBench(t)
	b.tailnet.Reserve("ht-ridge")
	b.plan("db", open("ht-ridge", 1))
	b.needsKey("ht-ridge", stateWaiting, 1)
	b.key("ht-ridge", 1, b.tailnet.Key())
	got := b.sees("ht-ridge", "connects", func(r nameReport) bool { return r.State == stateConnected })
	if got.FullName != "ht-ridge-1."+tailnet.Domain || got.Listening {
		t.Fatalf("unexpected report: %+v", got)
	}
	if _, err := b.dial("phone", "ht-ridge-1"); err == nil {
		t.Fatal("the wrong name accepts connections")
	}
	b.tailnet.Rename("ht-ridge-1", "ht-ridge")
	b.sees("ht-ridge", "listens", listening)
	b.tailnet.Rename("ht-ridge", "other")
	b.sees("ht-ridge", "closes", func(r nameReport) bool { return !r.Listening && r.FullName == "other."+tailnet.Domain })
}

func TestARemovedDeviceSaysSoAndWaitsForAKey(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge", "ht-valley")
	first := b.report("ht-ridge").DeviceID
	b.connect("phone", "ht-ridge")
	b.tailnet.Remove("ht-ridge")
	b.needsKey("ht-ridge", stateRemoved, 1)
	// Nothing can reach the app any more, but its session must not stay.
	b.until("the session ends", func() bool {
		b.mu.Lock()
		defer b.mu.Unlock()
		return b.sessions == 0
	})
	if !listening(b.report("ht-valley")) {
		t.Fatal("the other name stopped")
	}
	b.stop()
	b.start()
	b.plan("db", open("ht-ridge", 1), open("ht-valley", 1))
	b.needsKey("ht-ridge", stateRemoved, 1)
	b.plan("db", open("ht-ridge", 2), open("ht-valley", 1))
	b.needsKey("ht-ridge", stateRemoved, 2)
	b.key("ht-ridge", 2, b.tailnet.Key())
	if b.sees("ht-ridge", "listens", listening).DeviceID == first {
		t.Fatal("the removed device returned")
	}
	b.connect("phone", "ht-ridge")
}

func TestADeviceThatWasRemovedWhileThePublisherWasStopped(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	b.stop()
	b.tailnet.Remove("ht-ridge")
	b.start()
	b.plan("db", open("ht-ridge", 1))
	b.needsKey("ht-ridge", stateRemoved, 1)
}

func TestAnExpiredSignIn(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	b.tailnet.Expire("ht-ridge")
	b.needsKey("ht-ridge", stateExpired, 1)
	b.stop()
	b.start()
	b.plan("db", open("ht-ridge", 2))
	b.needsKey("ht-ridge", stateExpired, 2)
}

func TestTurningOffKeepsTheDevice(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	device := b.report("ht-ridge").DeviceID
	conn := b.connect("phone", "ht-ridge")
	b.plan("db", with(open("ht-ridge", 2), wantClosed))
	b.sees("ht-ridge", "is off", func(r nameReport) bool { return r.State == stateOff && r.Revision == 2 })
	if !ended(conn) {
		t.Fatal("the app is still connected")
	}
	// The device still exists in Tailscale, so its name stays visible, also after a restart.
	kept := func(r nameReport) bool {
		return r.State == stateOff && r.FullName == "ht-ridge."+tailnet.Domain && r.DeviceID == device
	}
	b.sees("ht-ridge", "keeps its name", kept)
	b.stop()
	b.start()
	b.plan("db", with(open("ht-ridge", 2), wantClosed))
	b.sees("ht-ridge", "still keeps its name", kept)
	b.plan("db", open("ht-ridge", 3))
	if b.sees("ht-ridge", "listens", listening).DeviceID != device {
		t.Fatal("the name returned as another device")
	}
}

func TestRetiringLetsAppsFinishAndCanBeUndone(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	conn := b.connect("phone", "ht-ridge")
	b.plan("db", with(open("ht-ridge", 2), wantRetire))
	b.sees("ht-ridge", "refuses new apps", func(r nameReport) bool { return r.Revision == 2 && !r.Listening && !r.Drained })
	b.echoes(conn)
	if _, err := b.dial("tablet", "ht-ridge"); err == nil {
		t.Fatal("a retiring name accepts connections")
	}
	b.plan("db", open("ht-ridge", 3))
	b.sees("ht-ridge", "listens again", listening)
	b.echoes(conn)
	b.connect("tablet", "ht-ridge").Close()
	b.plan("db", with(open("ht-ridge", 4), wantRetire))
	conn.Close()
	b.sees("ht-ridge", "is drained", func(r nameReport) bool { return r.Revision == 4 && r.Drained })
	b.send(map[string]any{"forget": forgetName{ID: "ht-ridge"}})
	b.until("the state is gone", func() bool {
		_, err := os.Stat(b.state.path("names", "ht-ridge"))
		return errors.Is(err, os.ErrNotExist)
	})
}

func TestANameThatIsDeletedWhileItJoinsNamesItsDeviceFirst(t *testing.T) {
	b := newBench(t)
	b.plan("db", open("ht-ridge", 1))
	b.needsKey("ht-ridge", stateWaiting, 1)
	b.key("ht-ridge", 1, b.tailnet.Key())
	// The device exists from here on, whether or not the publisher knows it already.
	b.until("the device joins", func() bool { return len(b.tailnet.Devices()) == 1 })
	device := b.tailnet.Devices()[0].ID
	b.plan("db", with(open("ht-ridge", 2), wantRetire))
	got := b.sees("ht-ridge", "is drained", func(r nameReport) bool { return r.Revision == 2 && r.Drained })
	if got.DeviceID != device {
		t.Fatalf("the device stays unknown: %+v", got)
	}
}

func TestAJoinThatWasInterruptedIsFinishedBeforeTheNameLeaves(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	device := b.report("ht-ridge").DeviceID
	b.stop()
	// As after a crash between the key and the first report.
	directory := b.state.path("names", "ht-ridge")
	if err := (remembered{Epoch: "db", Joining: true}).write(directory); err != nil {
		t.Fatal(err)
	}
	b.start()
	b.plan("db", with(open("ht-ridge", 2), wantRetire))
	got := b.sees("ht-ridge", "is drained", func(r nameReport) bool { return r.Revision == 2 && r.Drained })
	if got.DeviceID != device {
		t.Fatalf("the device stays unknown: %+v", got)
	}
}

func TestAPlanWithoutANameDeletesOnlyWhatWasRetiring(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge", "ht-valley", "ht-cove")
	stored := func(id string) bool {
		_, err := os.Stat(b.state.path("names", id, "tailscale", "tailscaled.state"))
		return err == nil
	}
	b.plan("db", open("ht-ridge", 1), with(open("ht-valley", 2), wantRetire), with(open("ht-cove", 2), wantRetire))
	b.sees("ht-valley", "retires", func(r nameReport) bool { return r.Drained })
	b.sees("ht-cove", "retires", func(r nameReport) bool { return r.Drained })
	// A restored database has another epoch, and may only have missed these names.
	b.plan("restored", with(open("ht-cove", 2), wantRetire))
	b.until("the names leave the reports", func() bool { return b.report("ht-ridge").ID == "" })
	b.plan("restored")
	b.until("the retired name is deleted", func() bool { return !stored("ht-cove") })
	time.Sleep(time.Second)
	if !stored("ht-ridge") || !stored("ht-valley") {
		t.Fatal("a name was deleted without a decision")
	}
	b.plan("restored", open("ht-ridge", 1))
	b.sees("ht-ridge", "returns", listening)
}

func TestNamesWorkWithoutTheKeeper(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	conn := b.connect("phone", "ht-ridge")
	b.control.Close()
	b.mu.Lock()
	b.conn.Close()
	b.conn = nil
	b.mu.Unlock()
	time.Sleep(2 * time.Second)
	b.echoes(conn)
	b.connect("tablet", "ht-ridge")
	b.openKeeper()
	b.plan("db", open("ht-ridge", 1))
	b.sees("ht-ridge", "is reported again", listening)
	// Something that this version does not know ends the connection, and changes no name.
	b.send(map[string]any{"names": "all"})
	b.until("the publisher returns", func() bool { return strings.Contains(b.logged(), "message_refused") })
	b.echoes(conn)
}

func (b *bench) logged() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.log.String()
}

func TestAnUnreachableTailscaleIsNotCalledConnected(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	b.tailnet.Refuse("offline", true)
	b.sees("ht-ridge", "is unreachable", func(r nameReport) bool {
		return r.State == stateConnecting && r.Code == "tailscale_unreachable" && r.Listening
	})
	b.tailnet.Refuse("offline", false)
	b.sees("ht-ridge", "connects again", listening)
}

func TestAStartWithoutInternetLosesNothing(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	b.stop()
	b.tailnet.Refuse("offline", true)
	b.start()
	b.plan("db", open("ht-ridge", 1))
	b.sees("ht-ridge", "tries", func(r nameReport) bool { return r.State == stateConnecting })
	for end := time.Now().Add(3 * settleTime); time.Now().Before(end); time.Sleep(100 * time.Millisecond) {
		if got := b.report("ht-ridge"); got.NeedsKey || got.State == stateRemoved {
			t.Fatalf("a missing connection was taken for a lost device: %+v", got)
		}
	}
	b.tailnet.Refuse("offline", false)
	b.sees("ht-ridge", "returns", listening)
}

func TestAMovedStateKeepsItsNamesAndLocksTheOriginal(t *testing.T) {
	b := newBench(t)
	b.published("ht-ridge")
	device := b.report("ht-ridge").DeviceID
	var packed bytes.Buffer
	if err := b.state.pack(&packed); !errors.Is(err, errRunning) || packed.Len() > 0 {
		t.Fatalf("a running state was packed: %v", err)
	}
	b.stop()
	if err := b.state.pack(&packed); err != nil {
		t.Fatal(err)
	}
	if err := b.state.pack(io.Discard); !errors.Is(err, errMoved) {
		t.Fatalf("the original was packed twice: %v", err)
	}
	original := b.state
	b.state = stateDir(t.TempDir())
	if err := b.state.unpack(bytes.NewReader(packed.Bytes())); err != nil {
		t.Fatal(err)
	}
	if err := b.state.unpack(bytes.NewReader(packed.Bytes())); err == nil {
		t.Fatal("an archive replaced the names of a working state")
	}
	b.start()
	b.plan("db", open("ht-ridge", 1))
	if b.sees("ht-ridge", "returns", listening).DeviceID != device {
		t.Fatal("the name returned as another device")
	}
	// The way back to the first computer.
	b.stop()
	packed.Reset()
	if err := errors.Join(b.state.pack(&packed), original.unpack(&packed)); err != nil {
		t.Fatal(err)
	}
	if moved, err := original.moved(); moved || err != nil {
		t.Fatal("the original is still marked")
	}
}
