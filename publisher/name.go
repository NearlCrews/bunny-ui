package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"tailscale.com/ipn"
)

const (
	lookEvery = time.Second
	// A stored device needs a moment before its state means anything.
	settleTime = 3 * time.Second
	// A key is valid for five minutes, and Tailscale may be out of reach until then.
	joinTime = 5 * time.Minute
	// A short interruption is not worth a word.
	offlineTime = 15 * time.Second
	startAgain  = 30 * time.Second
)

// name keeps one published name as the plan wants it. Only its own goroutine touches the device.
type name struct {
	id      string
	dir     string
	options options
	changed func()
	wake    chan struct{}
	quit    chan struct{}
	gone    chan struct{}

	mu     sync.Mutex
	wanted wantedName
	epoch  string
	inPlan bool
	// leftEpoch names the database whose plan does not contain this name.
	leftEpoch       string
	key             string
	keyReceived     bool
	keyAcknowledged bool
	deleting        bool
	report          nameReport

	// Owned by the goroutine.
	memory       remembered
	saved        remembered
	device       *device
	failure      string
	failedAt     int64
	startAfter   time.Time
	offlineSince time.Time
	wasRunning   bool
}

func newName(id string, dir string, options options, changed func()) (*name, error) {
	memory, err := readRemembered(dir)
	if err != nil {
		return nil, err
	}
	n := &name{
		id: id, dir: dir, options: options, changed: changed, memory: memory, saved: memory,
		wake: make(chan struct{}, 1), quit: make(chan struct{}), gone: make(chan struct{}),
	}
	n.wanted = wantedName{ID: id, State: wantClosed}
	go n.run()
	return n, nil
}

// What the plan and the keeper say

func (n *name) follow(wanted wantedName, epoch string) {
	n.mu.Lock()
	if n.wanted.Revision != wanted.Revision || n.epoch != epoch {
		n.key, n.keyReceived, n.keyAcknowledged = "", false, false
	}
	n.wanted, n.epoch, n.inPlan = wanted, epoch, true
	n.mu.Unlock()
	n.poke()
}

// leave handles a name that the plan does not contain. Its state stays, because an older
// database that was restored may miss it. A name that was already retiring in the same
// database is finished, and only the last message about it was lost.
func (n *name) leave(epoch string) {
	n.mu.Lock()
	n.wanted.State, n.inPlan, n.leftEpoch, n.key = wantClosed, false, epoch, ""
	n.mu.Unlock()
	n.poke()
}

func (n *name) useKey(key joinKey) {
	n.mu.Lock()
	accepted := n.report.NeedsKey && n.wanted.State == wantOpen && n.wanted.Revision == key.Revision && !n.keyReceived
	if accepted {
		n.key = key.Key
		n.keyReceived = true
	}
	n.mu.Unlock()
	n.poke()
}

func (n *name) forget() {
	n.mu.Lock()
	n.deleting = true
	n.mu.Unlock()
	n.poke()
}

func (n *name) poke() {
	select {
	case n.wake <- struct{}{}:
	default:
	}
}

func (n *name) current() (nameReport, bool) {
	n.mu.Lock()
	defer n.mu.Unlock()
	report := n.report
	if n.keyAcknowledged && report.Revision == n.wanted.Revision {
		report.KeyReceived = n.epoch
	}
	return report, n.inPlan && report.ID != ""
}

// The goroutine

func (n *name) run() {
	defer close(n.gone)
	ticker := time.NewTicker(lookEvery)
	defer ticker.Stop()
	for {
		select {
		case <-n.quit:
			n.stop()
			return
		case <-n.wake:
		case <-ticker.C:
		}
		if n.step() {
			return
		}
	}
}

// step brings the device closer to what is wanted. It returns true when the name is deleted.
func (n *name) step() bool {
	n.mu.Lock()
	wanted, key, deleting, inPlan := n.wanted, n.key, n.deleting, n.inPlan
	epoch, leftEpoch := n.epoch, n.leftEpoch
	n.key = ""
	n.mu.Unlock()

	if inPlan {
		n.memory.Epoch, n.memory.Retiring = epoch, wanted.State == wantRetire
	} else if n.memory.Retiring && n.memory.Epoch == leftEpoch {
		deleting = true
	}
	if deleting {
		return n.delete()
	}
	var report nameReport
	switch wanted.State {
	case wantOpen:
		report = n.open(wanted, key)
	case wantRetire:
		report = n.retire(wanted)
	default:
		n.stop()
		report = n.off()
	}
	if inPlan {
		n.save()
	}
	report.ID, report.Revision = n.id, wanted.Revision
	n.mu.Lock()
	acknowledge := key != "" && n.epoch == epoch && n.wanted.Revision == wanted.Revision
	if acknowledge {
		// The attempt now has a persisted joining state or a specific refusal.
		n.keyAcknowledged = true
	}
	different := n.report != report || acknowledge
	n.report = report
	n.mu.Unlock()
	if different {
		n.options.log("name", "publication", n.id, "state", report.State, "code", report.Code)
		n.changed()
	}
	return false
}

func (n *name) open(wanted wantedName, key string) nameReport {
	if n.device == nil {
		if report, waiting := n.begin(wanted, key); waiting {
			return report
		}
	}
	return n.observe(wanted)
}

// begin starts the device if it may. A device without a stored identity would open a sign-in
// page, so it needs a key. A lost one would only be refused again.
func (n *name) begin(wanted wantedName, key string) (nameReport, bool) {
	stored := n.memory.Joined || n.memory.Joining
	switch {
	case key != "":
		// The key belongs to a new device. Whatever is left of an old one could hide it.
		n.memory = remembered{Epoch: n.memory.Epoch, Joining: true}
		if err := errors.Join(os.RemoveAll(n.deviceDir()), n.memory.write(n.dir)); err != nil {
			return n.failed(wanted, "state_not_writable"), true
		}
		n.saved = n.memory
	case !stored:
		code := ""
		if n.failedAt == wanted.Revision {
			code = n.failure
		}
		return nameReport{State: stateWaiting, Code: code, NeedsKey: true}, true
	case n.memory.Lost != "" && wanted.Revision <= n.memory.LostAt:
		return nameReport{State: n.memory.Lost, NeedsKey: true}, true
	case time.Now().Before(n.startAfter):
		return nameReport{State: stateConnecting, Code: "start_failed"}, true
	}
	device, err := startDevice(n.id, n.deviceDir(), wanted.Label, key, n.options, n.poke)
	if err != nil {
		if key != "" {
			return n.failed(wanted, "start_failed"), true
		}
		n.startAfter = time.Now().Add(startAgain)
		return nameReport{State: stateConnecting, Code: "start_failed"}, true
	}
	n.device, n.wasRunning, n.offlineSince = device, false, time.Time{}
	return nameReport{}, false
}

// failed gives up on a key. Only a person can decide on another one.
func (n *name) failed(wanted wantedName, code string) nameReport {
	n.stop()
	n.failure, n.failedAt = code, wanted.Revision
	n.memory.Joining, n.memory.Joined = false, false
	n.memory.FullName, n.memory.DeviceID = "", ""
	os.RemoveAll(n.deviceDir())
	return nameReport{State: stateWaiting, Code: code, NeedsKey: true}
}

func (n *name) lost(wanted wantedName, state string) nameReport {
	n.stop()
	if n.memory.Lost == stateExpired {
		// A second try does not learn the date again, only that the device is not accepted.
		state = stateExpired
	}
	n.memory.Lost, n.memory.LostAt = state, wanted.Revision
	return nameReport{State: state, NeedsKey: true}
}

func (n *name) observe(wanted wantedName) nameReport {
	status, err := n.device.status()
	if err != nil {
		return nameReport{State: stateConnecting}
	}
	switch status.BackendState {
	case ipn.Running.String():
		if status.Self == nil || status.Self.DNSName == "" {
			break
		}
		n.wasRunning = true
		n.memory.Joining, n.memory.Joined, n.memory.Lost, n.memory.LostAt = false, true, "", 0
		n.memory.FullName = strings.TrimSuffix(status.Self.DNSName, ".")
		n.memory.DeviceID = string(status.Self.ID)
		return n.serve(wanted, status.Self.Online)
	case ipn.NeedsLogin.String():
		since := time.Since(n.device.startedAt)
		switch {
		case n.wasRunning || (n.memory.Joined && since > settleTime):
			if status.Self != nil && status.Self.KeyExpiry != nil && status.Self.KeyExpiry.Before(time.Now()) {
				return n.lost(wanted, stateExpired)
			}
			return n.lost(wanted, stateRemoved)
		case n.memory.Joined:
		case n.device.withKey && n.device.refused.Load():
			return n.failed(wanted, "key_not_accepted")
		case n.device.withKey && since > joinTime, !n.device.withKey && since > settleTime:
			return n.failed(wanted, "not_joined")
		}
	case ipn.NeedsMachineAuth.String():
		return nameReport{State: stateConnecting, Code: "needs_approval"}
	}
	return nameReport{State: stateConnecting}
}

// serve opens the port only when Tailscale gave the device the name that was asked for. A
// taken name comes back with a number, and nobody would look for the radio there.
func (n *name) serve(wanted wantedName, online bool) nameReport {
	report := nameReport{State: stateConnected, FullName: n.memory.FullName, DeviceID: n.memory.DeviceID}
	label, _, _ := strings.Cut(report.FullName, ".")
	if label != wanted.Label || wanted.State != wantOpen {
		n.device.unlisten()
	} else if err := n.device.listen(n.poke); err != nil {
		report.Code = "listen_failed"
	}
	report.Listening = n.device.listener != nil
	if online {
		n.offlineSince = time.Time{}
	} else if n.offlineSince.IsZero() {
		n.offlineSince = time.Now()
	} else if time.Since(n.offlineSince) > offlineTime {
		report.State, report.Code = stateConnecting, "tailscale_unreachable"
	}
	return report
}

// off describes a name without a running device. The device in Tailscale keeps its name.
func (n *name) off() nameReport {
	report := nameReport{State: stateOff}
	if n.memory.Joined && n.memory.Lost == "" {
		report.FullName, report.DeviceID = n.memory.FullName, n.memory.DeviceID
	}
	return report
}

// retire refuses new apps and lets the connected ones finish. The keeper sets the limit. A
// name that is still joining is not finished, because its device needs to be deleted too.
func (n *name) retire(wanted wantedName) nameReport {
	if n.device == nil && n.memory.Joining {
		if report, waiting := n.begin(wanted, ""); waiting {
			report.NeedsKey = false
			return report
		}
	}
	if n.device == nil {
		report := n.off()
		report.Drained = true
		return report
	}
	n.device.unlisten()
	report := n.observe(wanted)
	report.NeedsKey = false
	report.Drained = n.device == nil || (!n.memory.Joining && n.device.connected() == 0)
	return report
}

func (n *name) stop() {
	if n.device != nil {
		n.device.close()
		n.device = nil
	}
}

func (n *name) delete() bool {
	if n.device != nil {
		n.device.signOut()
		n.stop()
	}
	if err := os.RemoveAll(n.dir); err != nil {
		n.options.log("name_not_deleted", "publication", n.id)
		return false
	}
	return true
}

func (n *name) save() {
	if n.memory == n.saved {
		return
	}
	if err := n.memory.write(n.dir); err != nil {
		n.options.log("name_not_saved", "publication", n.id)
		return
	}
	n.saved = n.memory
}

func (n *name) deviceDir() string { return filepath.Join(n.dir, "tailscale") }
