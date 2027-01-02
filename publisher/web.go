package main

import (
	"cmp"
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"time"

	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
)

const (
	// A link stays valid at Tailscale for seven days. Nobody waits that long, and whoever finds
	// it could add BunnyUI to another network.
	signInTime = 30 * time.Minute
	// How long a new name may take. One that a person set at Tailscale by hand never follows.
	renameTime = time.Minute
	// The library asks for a link at its start, but not for a device whose sign-in ended.
	askForLink = 5 * time.Second
	// A device must be connected to sign out.
	signOutTime = 20 * time.Second
)

// webName keeps the one name of the web page. A person adds it through a sign-in page of
// Tailscale, so it belongs to that person and has no key and no tag.
type webName struct {
	worker
	dir     string
	options options
	changed func()

	mu     sync.Mutex
	wanted *wantedWeb
	epoch  string
	report webReport

	// phone is the port of the apps, which has a report of its own.
	phone phonePort

	// Owned by the goroutine.
	memory     webMemory
	saved      webMemory
	device     *device
	site       *site
	label      string
	oldName    string
	renamedAt  time.Time
	askedAt    time.Time
	startAfter time.Time
	outage     outage
	wasRunning bool
	// linked says that the person got a link, so a missing one means that somebody used it.
	linked bool
	// running is what Tailscale said last about a device that is connected.
	running *ipnstate.Status
}

// webMemory is what must survive a restart, apart from the device itself.
type webMemory struct {
	// The press that was handled last, and the database that it came from.
	Epoch string `json:"epoch"`
	Press int64  `json:"press,omitempty"`
	// Pending says that a sign-in is going on since PressedAt, in seconds.
	Pending   bool  `json:"pending,omitempty"`
	PressedAt int64 `json:"pressed_at,omitempty"`
	Joined    bool  `json:"joined,omitempty"`
	ExpiresAt int64 `json:"expires_at,omitempty"`
	// Lost says why only a person can go on: expired, removed, or late.
	Lost string `json:"lost,omitempty"`
}

func newWebName(dir string, options options, changed func()) (*webName, error) {
	memory, err := readMemory[webMemory](filepath.Join(dir, "web.json"))
	w := &webName{worker: newWorker(), dir: dir, options: options, changed: changed, memory: memory, saved: memory}
	go w.run(w.step, w.stop)
	return w, err
}

// follow takes what the plan says. A plan without this name stops the device and keeps its
// state, because an older database that was restored may miss it.
func (w *webName) follow(wanted *wantedWeb, epoch string) {
	w.mu.Lock()
	w.wanted, w.epoch = wanted, epoch
	w.mu.Unlock()
	w.poke()
}

func (w *webName) current() *webReport {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.wanted == nil || w.report.State == "" {
		return nil
	}
	report := w.report
	return &report
}

func (w *webName) step() bool {
	w.mu.Lock()
	wanted, epoch := w.wanted, w.epoch
	w.mu.Unlock()
	var report webReport
	w.running = nil
	switch {
	case wanted == nil:
		w.stop()
		report.State = stateOff
	case wanted.State == wantRetire:
		report = w.remove(*wanted)
	default:
		report = w.open(*wanted, epoch)
		report.Fresh = !w.memory.Joined
	}
	if w.memory != w.saved {
		if err := w.save(); err != nil {
			w.options.log("name_not_saved", "publication", webID)
		}
	}
	w.phone.follow(w, wanted)
	if wanted != nil {
		report.Revision = wanted.Revision
	}
	w.mu.Lock()
	different := w.report != report
	w.report = report
	w.mu.Unlock()
	if different {
		w.options.log("name", "publication", webID, "state", report.State, "code", report.Code)
		w.changed()
	}
	return false
}

func (w *webName) open(wanted wantedWeb, epoch string) webReport {
	if w.memory.Pending && w.memory.Epoch != epoch {
		w.endSignIn("")
	}
	if wanted.SignIn != 0 && (w.memory.Epoch != epoch || w.memory.Press != wanted.SignIn) {
		w.memory.Epoch, w.memory.Press = epoch, wanted.SignIn
		w.memory.Pending, w.memory.PressedAt = true, time.Now().Unix()
		if err := w.save(); err != nil {
			w.memory = w.saved
			return webReport{State: stateSignIn, Code: "state_not_writable"}
		}
	}
	if w.memory.Pending && time.Since(time.Unix(w.memory.PressedAt, 0)) > w.signInTime() {
		w.endSignIn("late")
	}
	if !w.memory.Pending && (!w.memory.Joined || w.memory.Lost != "") {
		w.stop()
		return webReport{State: stateSignIn, Code: w.memory.Lost}
	}
	if w.device == nil {
		if time.Now().Before(w.startAfter) || w.start(wanted.Label) != nil {
			return webReport{State: stateConnecting, Code: "start_failed"}
		}
	}
	if w.label != wanted.Label && w.device.rename(wanted.Label) == nil {
		w.label, w.oldName, w.renamedAt = wanted.Label, w.report.FullName, time.Now()
	}
	report := w.observe()
	if report.State != stateReady {
		return report
	}
	switch {
	case w.label != wanted.Label:
		report.State, report.Code = stateConnecting, "rename_failed"
	case report.FullName == w.oldName && !strings.HasPrefix(report.FullName, w.label+".") &&
		time.Since(w.renamedAt) < cmp.Or(w.options.renameTime, renameTime):
		// The new preference can reach the device before the DNS name changes.
		report.State = stateConnecting
	default:
		w.oldName = ""
	}
	return report
}

func (w *webName) signInTime() time.Duration {
	if w.options.signInTime != 0 {
		return w.options.signInTime
	}
	return signInTime
}

// endSignIn cancels an unfinished sign-in. A device that never joined loses its identity, so
// that a later approval of the old link adds nothing that works.
func (w *webName) endSignIn(reason string) {
	w.memory.Pending = false
	if w.memory.Joined {
		return
	}
	w.stop()
	w.memory.Lost = reason
	os.RemoveAll(w.deviceDir())
}

func (w *webName) start(label string) error {
	// The identity of a lost device stays, so that the same one comes back after the sign-in.
	device, err := startDevice(w.deviceDir(), label, "", nil, w.options, w.poke)
	if err != nil {
		w.startAfter = time.Now().Add(startAgain)
		return err
	}
	w.device, w.label, w.askedAt = device, label, time.Now()
	w.oldName = ""
	w.wasRunning, w.linked, w.outage = false, false, outage{}
	w.site = &site{pagePath: w.options.pagePath, certificates: certificates{source: w.options.certificate}}
	if w.site.certificates.source == nil {
		w.site.certificates.source = device.client.CertPair
	}
	return nil
}

func (w *webName) observe() webReport {
	status, err := w.device.status()
	if err != nil {
		return webReport{State: stateConnecting}
	}
	switch status.BackendState {
	case ipn.Running.String():
		if status.Self == nil || status.Self.DNSName == "" {
			break
		}
		w.wasRunning, w.running = true, status
		w.joined(status)
		return w.serve(status)
	case ipn.NeedsMachineAuth.String():
		// The person signed in. Only the last word of an administrator is missing.
		w.joined(status)
		return webReport{State: stateNeedsAdmin, Account: account(status)}
	case ipn.NeedsLogin.String():
		if w.memory.Pending && status.AuthURL != "" {
			w.outage, w.linked = outage{}, true
			return webReport{State: stateApproval, SignInURL: status.AuthURL}
		}
		if w.memory.Pending {
			if time.Since(w.askedAt) > askForLink {
				w.askedAt = time.Now()
				w.device.askForLink()
			}
			return w.withoutLink()
		}
		if w.wasRunning || time.Since(w.device.startedAt) > settleTime {
			w.memory.Lost = stateRemoved
			if expired(status) || (w.memory.ExpiresAt != 0 && time.Now().Unix() >= w.memory.ExpiresAt) {
				w.memory.Lost = stateExpired
			}
			w.stop()
			return webReport{State: stateSignIn, Code: w.memory.Lost}
		}
	}
	if w.memory.Pending && !w.memory.Joined {
		return w.withoutLink()
	}
	return webReport{State: stateConnecting, Code: w.silence()}
}

func (w *webName) withoutLink() webReport {
	if w.linked {
		return webReport{State: stateConnecting, Code: w.silence()}
	}
	return webReport{State: stateApproval, Code: w.silence()}
}

// silence names the likely cause when Tailscale has said nothing for a while.
func (w *webName) silence() string {
	if w.outage.matters(false) {
		return "tailscale_unreachable"
	}
	return ""
}

func (w *webName) joined(status *ipnstate.Status) {
	w.memory.Joined, w.memory.Pending, w.memory.Lost = true, false, ""
	w.memory.ExpiresAt = 0
	if status.Self != nil && status.Self.KeyExpiry != nil {
		w.memory.ExpiresAt = status.Self.KeyExpiry.Unix()
	}
}

// account names who approved the device. One with a tag belongs to nobody.
func account(status *ipnstate.Status) string {
	if status.Self == nil || status.Self.IsTagged() {
		return ""
	}
	return status.User[status.Self.UserID].LoginName
}

func moment(at time.Time) string { return at.UTC().Format(time.RFC3339) }

// serve opens the page once nothing is missing any more. Any name that Tailscale assigned is
// good, because the address with that name is what the person gets to see.
func (w *webName) serve(status *ipnstate.Status) webReport {
	name := strings.TrimSuffix(status.Self.DNSName, ".")
	report := webReport{State: stateConnecting, FullName: name, Account: account(status)}
	if w.memory.ExpiresAt != 0 {
		report.ExpiresAt = moment(time.Unix(w.memory.ExpiresAt, 0))
	}
	unreachable := w.outage.matters(status.Self.Online)
	if status.CurrentTailnet == nil || !status.CurrentTailnet.MagicDNSEnabled {
		report.State = stateNoMagicDNS
		return report
	}
	if !slices.Contains(status.CertDomains, name) {
		report.State = stateNoHTTPS
		return report
	}
	valid, retryAt := w.site.certificates.look(w.device.ctx, name, w.device.running.Go, w.poke)
	if !valid {
		if report.Code = "certificate"; !retryAt.IsZero() {
			report.State, report.Code, report.RetryAt = stateNoCertificate, "", moment(retryAt)
		}
		return report
	}
	w.site.name.Store(&name)
	if err := w.site.open(w.device); err != nil {
		report.Code = "listen_failed"
	} else if _, err := os.Stat(w.options.pagePath); err != nil {
		// The app makes this socket when it starts. Without it, a visitor gets no page.
		report.Code = "page_not_ready"
	} else if unreachable {
		report.Code = "tailscale_unreachable"
	} else {
		report.State = stateReady
	}
	return report
}

// remove signs the device out and deletes its identity. Without a stored token, its entry at
// Tailscale stays until a person deletes it there.
func (w *webName) remove(wanted wantedWeb) webReport {
	if w.device == nil && w.memory.Joined && w.memory.Lost == "" {
		if err := w.start(wanted.Label); err != nil {
			w.options.log("name_not_signed_out", "publication", webID)
		}
	}
	if w.device != nil {
		if w.phone.close(w.device) {
			// The apps learn of the end only while the device is still connected.
			time.Sleep(farewell)
		}
		status, err := w.device.status()
		running := err == nil && status.BackendState == ipn.Running.String()
		if w.memory.Joined && !running && time.Since(w.device.startedAt) < signOutTime {
			return webReport{State: stateConnecting}
		}
		w.device.signOut()
		w.stop()
	}
	if err := os.RemoveAll(w.dir); err != nil {
		w.options.log("name_not_deleted", "publication", webID)
		return webReport{State: stateOff, Code: "state_not_writable"}
	}
	w.memory, w.saved = webMemory{}, webMemory{}
	return webReport{State: stateOff, Removed: true}
}

func (w *webName) stop() {
	if w.device != nil {
		w.phone.close(w.device)
		w.site.close()
		w.device.close()
		w.device, w.site, w.running = nil, nil, nil
	}
}

func (w *webName) save() error {
	err := writeMemory(filepath.Join(w.dir, "web.json"), w.memory)
	if err == nil {
		w.saved = w.memory
	}
	return err
}

func (w *webName) deviceDir() string { return filepath.Join(w.dir, "tailscale") }

func (d *device) askForLink() error {
	ctx, cancel := context.WithTimeout(context.Background(), askTimeout)
	defer cancel()
	return d.client.StartLoginInteractive(ctx)
}

func (d *device) rename(label string) error {
	ctx, cancel := context.WithTimeout(context.Background(), askTimeout)
	defer cancel()
	_, err := d.client.EditPrefs(ctx, &ipn.MaskedPrefs{Prefs: ipn.Prefs{Hostname: label}, HostnameSet: true})
	return err
}
