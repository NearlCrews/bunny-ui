package main

import (
	"bufio"
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"bunnyui/publisher/internal/tailnet"
)

const page = "bunnyui." + tailnet.Domain

var realLink = regexp.MustCompile(`^https://login\.tailscale\.com/a/[A-Za-z0-9]+$`)

// askWeb sends a plan with the web name only. A press of 0 asks for no sign-in.
func (b *bench) askWeb(epoch, label string, revision, press int64) {
	b.t.Helper()
	b.sendWeb(epoch, wantedWeb{Revision: revision, Label: label, State: wantOpen, SignIn: press})
}

func (b *bench) sendWeb(epoch string, wanted wantedWeb) {
	b.t.Helper()
	b.send(map[string]any{"plan": plan{Epoch: epoch, Names: []wantedName{}, Web: &wanted}})
}

func (b *bench) seesWeb(what string, met func(webReport) bool) webReport {
	b.t.Helper()
	got := func() webReport {
		b.mu.Lock()
		defer b.mu.Unlock()
		return b.web
	}
	b.until("the web name "+what, func() bool { return met(got()) })
	return got()
}

func (b *bench) webIs(state, code string) webReport {
	b.t.Helper()
	return b.seesWeb("is "+state+" "+code, func(r webReport) bool { return r.State == state && r.Code == code })
}

func (b *bench) link() string {
	b.t.Helper()
	got := b.seesWeb("has a link", func(r webReport) bool { return r.State == stateApproval && r.SignInURL != "" })
	if !realLink.MatchString(got.SignInURL) {
		b.t.Fatalf("unexpected link: %q", got.SignInURL)
	}
	return got.SignInURL
}

func (b *bench) approve() {
	b.t.Helper()
	if link := b.link(); !b.tailnet.Approve(link) {
		b.t.Fatalf("nobody knows the link %s", link)
	}
}

// ready brings the web name to life.
func (b *bench) ready() webReport {
	b.t.Helper()
	b.askWeb("db", "bunnyui", 1, 1)
	b.approve()
	return b.webIs(stateReady, "")
}

// app is the page behind the private socket.
func (b *bench) app(handler http.HandlerFunc) *http.Server {
	b.t.Helper()
	listener, err := net.Listen("unix", filepath.Join(b.sockets, "web.sock"))
	if err != nil {
		b.t.Fatal(err)
	}
	server := &http.Server{Handler: handler}
	go server.Serve(listener)
	b.t.Cleanup(func() { server.Close() })
	return server
}

// browser is one on a phone of the tailnet.
func (b *bench) browser(phone string) *http.Client {
	transport := &http.Transport{
		ForceAttemptHTTP2: true,
		TLSClientConfig:   &tls.Config{RootCAs: b.tailnet.Authorities()},
		DialContext: func(ctx context.Context, _, address string) (net.Conn, error) {
			_, port, err := net.SplitHostPort(address)
			if err != nil {
				return nil, err
			}
			return b.tailnet.Dial(ctx, phone, b.tailnet.Devices()[0].Label, port)
		},
	}
	b.t.Cleanup(transport.CloseIdleConnections)
	return &http.Client{Transport: transport, Timeout: 20 * time.Second}
}

func TestALinkOpensThePageInTheTailnet(t *testing.T) {
	b := newBench(t)
	var seen *http.Request
	app := b.app(func(w http.ResponseWriter, r *http.Request) {
		seen = r
		io.WriteString(w, "the page")
	})
	b.askWeb("db", "bunnyui", 1, 0)
	if got := b.webIs(stateSignIn, ""); got.SignInURL != "" || got.Revision != 1 || !got.Fresh {
		t.Fatalf("a sign-in without a press: %+v", got)
	}
	if len(b.tailnet.Devices()) != 0 {
		t.Fatal("a device without a press")
	}
	got := b.ready()
	expires, err := time.Parse(time.RFC3339, got.ExpiresAt)
	if got.FullName != page || got.Account == "" || got.Fresh || err != nil || time.Until(expires) < 179*24*time.Hour {
		t.Fatalf("unexpected report: %+v %v", got, err)
	}
	if devices := b.tailnet.Devices(); len(devices) != 1 || len(devices[0].Tags) != 0 {
		t.Fatalf("unexpected devices: %+v", devices)
	}

	browser := b.browser("phone")
	request, _ := http.NewRequest(http.MethodGet, "https://"+page+"/nodes?page=2", nil)
	for _, header := range []string{"X-Forwarded-For", "X-Forwarded-Host", "X_Forwarded_For", "Forwarded", "X-Real-Ip", "Tailscale-User-Login"} {
		request.Header[header] = []string{"100.64.9.9"}
	}
	answer, err := browser.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(answer.Body)
	answer.Body.Close()
	if string(body) != "the page" || answer.ProtoMajor != 2 {
		t.Fatalf("unexpected answer: %q over %s", body, answer.Proto)
	}
	if seen.Host != page || seen.URL.String() != "/nodes?page=2" {
		t.Fatalf("the app saw %s %s", seen.Host, seen.URL)
	}
	for header, values := range seen.Header {
		if aboutOrigin(header) && (header != "X-Forwarded-For" || len(values) != 1 || values[0] != b.tailnet.Address("phone")) {
			t.Errorf("the app saw %s: %v", header, values)
		}
	}

	other, _ := http.NewRequest(http.MethodGet, "https://"+page+"/", nil)
	other.Host = "evil.example"
	if answer, err = browser.Do(other); err != nil || answer.StatusCode != http.StatusMisdirectedRequest {
		t.Fatalf("another host: %v %v", answer, err)
	}
	answer.Body.Close()
	if short, err := browser.Get("https://bunnyui/"); err == nil {
		short.Body.Close()
		t.Fatal("the short name has a certificate")
	}
	for _, port := range []string{"80", "4403", "4180"} {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		if conn, err := b.tailnet.Dial(ctx, "phone", "bunnyui", port); err == nil {
			conn.Close()
			t.Errorf("port %s is open", port)
		}
		cancel()
	}

	app.Close()
	if answer, err = browser.Get("https://" + page + "/"); err != nil || answer.StatusCode != http.StatusBadGateway {
		t.Fatalf("without the app: %v %v", answer, err)
	}
	body, _ = io.ReadAll(answer.Body)
	answer.Body.Close()
	if !strings.Contains(string(body), startingText) {
		t.Fatalf("without the app: %q", body)
	}
	b.webIs(stateConnecting, "page_not_ready")
	if strings.Contains(b.logged(), "login.tailscale.com") {
		t.Fatal("the link is in the log")
	}
}

func TestThePageReturnsAfterARestartWithoutAPress(t *testing.T) {
	b := newBench(t)
	b.app(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "the page") })
	b.ready()
	b.stop()
	b.start()
	b.askWeb("db", "bunnyui", 1, 0)
	b.webIs(stateReady, "")
	// A database that was restored may miss the name. Its device then waits for it.
	b.plan("restored")
	b.seesWeb("leaves the report", func(r webReport) bool { return r.State == "" })
	b.askWeb("restored", "bunnyui", 1, 0)
	if got := b.webIs(stateReady, ""); got.FullName != page || len(b.tailnet.Devices()) != 1 {
		t.Fatalf("another device returned: %+v", got)
	}
}

func TestAnEventStreamPassesAtOnce(t *testing.T) {
	b := newBench(t)
	next := make(chan string)
	b.app(func(w http.ResponseWriter, _ *http.Request) {
		stream := http.NewResponseController(w)
		w.Header().Set("Content-Type", "text/event-stream")
		stream.Flush()
		for text := range next {
			io.WriteString(w, text+"\n")
			stream.Flush()
		}
	})
	b.ready()
	answer, err := b.browser("phone").Get("https://" + page + "/events")
	if err != nil {
		t.Fatal(err)
	}
	lines := bufio.NewReader(answer.Body)
	for _, text := range []string{"one", "two"} {
		next <- text
		if line, err := lines.ReadString('\n'); err != nil || line != text+"\n" {
			t.Fatalf("%q %v", line, err)
		}
	}
	close(next)
	answer.Body.Close()
}

func TestASignInThatNobodyFinishesEnds(t *testing.T) {
	b := newBench(t)
	b.stop()
	b.signIn = 4 * time.Second
	b.start()
	b.askWeb("db", "bunnyui", 1, 1)
	link := b.link()
	b.webIs(stateSignIn, "late")
	if _, err := os.Stat(b.state.path("names", webID, "tailscale")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the identity stays: %v", err)
	}
	b.tailnet.Approve(link)
	// The same press must not start again, also after a restart.
	b.stop()
	b.start()
	b.askWeb("db", "bunnyui", 1, 1)
	b.webIs(stateSignIn, "late")
	time.Sleep(2 * time.Second)
	b.webIs(stateSignIn, "late")
	b.askWeb("db", "bunnyui", 1, 2)
	if b.link() == link {
		t.Fatal("the old link returned")
	}
}

func TestWhatIsMissingInTheTailnetHasItsOwnState(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	for _, missing := range []string{"approval", "dns", "https", "certificate"} {
		b.tailnet.Refuse(missing, true)
	}
	b.askWeb("db", "bunnyui", 1, 1)
	b.approve()
	b.webIs(stateNeedsAdmin, "")
	b.tailnet.Accept("bunnyui")
	if got := b.webIs(stateNoMagicDNS, ""); got.FullName != page {
		t.Fatalf("unexpected report: %+v", got)
	}
	b.tailnet.Refuse("dns", false)
	b.webIs(stateNoHTTPS, "")
	b.tailnet.Refuse("https", false)
	got := b.webIs(stateNoCertificate, "")
	retry, err := time.Parse(time.RFC3339, got.RetryAt)
	if err != nil || time.Until(retry) <= 0 || time.Until(retry) > time.Minute {
		t.Fatalf("unexpected time of the next try: %+v", got)
	}
}

func TestATakenNameWorksUnderAnotherAndCanChange(t *testing.T) {
	b := newBench(t)
	b.app(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, r.Host) })
	b.tailnet.Reserve("bunnyui")
	if got := b.ready(); got.FullName != "bunnyui-1."+tailnet.Domain {
		t.Fatalf("unexpected name: %+v", got)
	}
	device := b.tailnet.Devices()[0].ID
	b.failPath.Store("/localapi/v0/prefs")
	b.askWeb("db", "ridge", 2, 1)
	pending := b.seesWeb("tried the new name", func(r webReport) bool { return r.Revision == 2 })
	if pending.State != stateConnecting || pending.Code != "rename_failed" || pending.Account == "" {
		t.Fatalf("unexpected rename report: %+v", pending)
	}
	b.failPath.Store("")
	renamed := "ridge." + tailnet.Domain
	if got := b.webIs(stateReady, ""); got.FullName != renamed || got.Revision != 2 {
		t.Fatalf("unexpected address after retry: %+v", got)
	}
	if b.tailnet.Devices()[0].ID != device {
		t.Fatal("the name moved to another device")
	}
	answer, err := b.browser("phone").Get("https://" + renamed + "/")
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(answer.Body)
	answer.Body.Close()
	if string(body) != renamed {
		t.Fatalf("the app saw %q", body)
	}
}

func TestANameGivenByHandStaysAndWorks(t *testing.T) {
	b := newBench(t)
	b.stop()
	b.rename = 3 * time.Second
	b.start()
	b.app(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, r.Host) })
	b.ready()
	b.tailnet.Rename("bunnyui", "roof")
	given := "roof." + tailnet.Domain
	b.seesWeb("has the name given by hand", func(r webReport) bool {
		return r.State == stateReady && r.FullName == given
	})
	b.askWeb("db", "ridge", 2, 1)
	b.seesWeb("waits for the new name", func(r webReport) bool {
		return r.Revision == 2 && r.State == stateConnecting
	})
	if got := b.webIs(stateReady, ""); got.FullName != given || got.Revision != 2 {
		t.Fatalf("unexpected address: %+v", got)
	}
	answer, err := b.browser("phone").Get("https://" + given + "/")
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(answer.Body)
	answer.Body.Close()
	if string(body) != given {
		t.Fatalf("the app saw %q", body)
	}
}

func TestASignInThatEndedReturnsToTheSameName(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	b.ready()
	b.tailnet.Expire("bunnyui")
	b.webIs(stateSignIn, stateExpired)
	b.stop()
	b.start()
	b.askWeb("db", "bunnyui", 1, 1)
	b.webIs(stateSignIn, stateExpired)
	b.askWeb("db", "bunnyui", 1, 2)
	b.approve()
	if got := b.webIs(stateReady, ""); got.FullName != page || got.ExpiresAt == "" {
		t.Fatalf("unexpected report: %+v", got)
	}
}

func TestADeviceThatWasRemovedInTailscaleNeedsANewSignIn(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	b.ready()
	b.tailnet.Remove("bunnyui")
	b.webIs(stateSignIn, stateRemoved)
	b.askWeb("db", "bunnyui", 1, 2)
	b.approve()
	if got := b.webIs(stateReady, ""); got.FullName != page {
		t.Fatalf("unexpected report: %+v", got)
	}
}

func TestRemovingTheWebNameDeletesItsIdentity(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	b.ready()
	b.sendWeb("db", wantedWeb{Revision: 2, Label: "bunnyui", State: wantRetire})
	b.seesWeb("is removed", func(r webReport) bool { return r.Removed && r.Revision == 2 && r.State == stateOff })
	if _, err := os.Stat(b.state.path("names", webID)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the identity stays: %v", err)
	}
	b.askWeb("db", "bunnyui", 1, 0)
	b.webIs(stateSignIn, "")
}

func TestASimilarNumberFromAnotherDatabaseIsANewPress(t *testing.T) {
	b := newBench(t)
	b.stop()
	b.signIn = 4 * time.Second
	b.start()
	b.askWeb("db", "bunnyui", 1, 1)
	b.webIs(stateSignIn, "late")
	b.askWeb("other", "bunnyui", 2, 1)
	link := b.link()
	b.stop()
	b.start()
	b.askWeb("restored", "bunnyui", 3, 0)
	got := b.seesWeb("follows the restored plan", func(r webReport) bool { return r.Revision == 3 })
	if got.State != stateSignIn || got.SignInURL != "" {
		t.Fatal("a sign-in resumed without a press")
	}
	if _, err := os.Stat(b.state.path("names", webID, "tailscale")); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("the unapproved identity stayed")
	}
	b.askWeb("restored", "bunnyui", 4, 1)
	if b.link() == link {
		t.Fatal("the old sign-in link returned")
	}
}

func TestNothingOpensToThePublicInternet(t *testing.T) {
	files, err := filepath.Glob("*.go")
	if err != nil || len(files) == 0 {
		t.Fatal(err)
	}
	listeners := 0
	for _, file := range files {
		if strings.HasSuffix(file, "_test.go") {
			continue
		}
		raw, err := os.ReadFile(file)
		if err != nil {
			t.Fatal(err)
		}
		for _, call := range []string{"ListenFunnel", "ListenService", "SetServeConfig", "ListenPacket", "http.ListenAndServe", "net.Listen("} {
			if strings.Contains(string(raw), call) {
				t.Errorf("%s uses %s", file, call)
			}
		}
		listeners += strings.Count(string(raw), ".server.Listen(")
	}
	if listeners != 2 {
		t.Errorf("%d ports in place of two", listeners)
	}
}

func TestNobodyBlocksTheOthersWithConnections(t *testing.T) {
	inner, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	listener := &limitedListener{Listener: inner}
	defer listener.Close()
	accepted := make(chan net.Conn, maxBrowsers+1)
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			accepted <- conn
		}
	}()
	dial := func() net.Conn {
		conn, err := net.Dial("tcp", inner.Addr().String())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { conn.Close() })
		return conn
	}
	for range maxBrowsers {
		dial()
	}
	first := <-accepted
	for range maxBrowsers - 1 {
		<-accepted
	}
	if !ended(dial()) {
		t.Fatal("one connection too many")
	}
	first.Close()
	first.Close()
	dial()
	select {
	case <-accepted:
	case <-time.After(patience):
		t.Fatal("no connection after one ended")
	}
	if got := listener.open.Load(); got != maxBrowsers {
		t.Fatalf("%d connections are counted", got)
	}
}

func TestTheWebNameSaysThatTheInternetIsGone(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	b.tailnet.Refuse("offline", true)
	b.askWeb("db", "bunnyui", 1, 1)
	b.webIs(stateApproval, "tailscale_unreachable")
	b.tailnet.Refuse("offline", false)
	b.ready()

	b.stop()
	b.tailnet.Refuse("offline", true)
	b.start()
	b.askWeb("db", "bunnyui", 1, 1)
	b.webIs(stateConnecting, "tailscale_unreachable")
	b.tailnet.Refuse("offline", false)
	b.webIs(stateReady, "")
}
