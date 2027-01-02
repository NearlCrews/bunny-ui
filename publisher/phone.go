package main

import (
	"context"
	"net"
	"strings"
	"sync"
	"sync/atomic"

	"tailscale.com/client/local"
	"tailscale.com/tailcfg"
)

// phonePort leads apps to one radio through the name of the web page. That device belongs to a
// person, so the rules for the tag of BunnyUI do not apply to it. Instead, only devices of the
// same account may use the port, and only of the account that a person confirmed for it.
type phonePort struct {
	// radio is what the port leads to at present. Each new connection reads it.
	radio atomic.Pointer[phoneRadio]

	mu     sync.Mutex
	report nameReport
}

type phoneRadio struct {
	id   string
	user tailcfg.UserID
}

func (p *phonePort) current() (nameReport, bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.report, p.report.ID != ""
}

// follow opens the port, or closes it as soon as one condition is no longer true.
func (p *phonePort) follow(w *webName, wanted *wantedWeb) {
	var report nameReport
	if wanted == nil || wanted.Phone == nil {
		p.close(w.device)
	} else {
		report = p.serve(w, *wanted.Phone)
		report.ID, report.Revision = wanted.Phone.ID, wanted.Phone.Revision
	}
	p.mu.Lock()
	different := p.report != report
	p.report = report
	p.mu.Unlock()
	if different {
		w.options.log("phone", "publication", report.ID, "state", report.State, "code", report.Code)
		w.changed()
	}
}

func (p *phonePort) serve(w *webName, wanted wantedPhone) nameReport {
	status := w.running
	if wanted.State == wantClosed || status == nil {
		p.close(w.device)
		if wanted.State == wantClosed {
			return nameReport{State: stateOff, Drained: true}
		}
		return nameReport{State: stateConnecting, Code: phoneNotConnected, Drained: true}
	}
	report := nameReport{State: stateConnected, FullName: strings.TrimSuffix(status.Self.DNSName, ".")}
	if status.Self.IsTagged() {
		// All devices with a tag count as one user, so the account would say nothing.
		report.Code = phoneTagged
	} else if account(status) != wanted.Account {
		report.Code = phoneOther
	}
	if report.Code != "" {
		p.close(w.device)
		report.Drained = true
		return report
	}
	radio := phoneRadio{wanted.ID, status.Self.UserID}
	if last := p.radio.Load(); last != nil && *last != radio {
		p.close(w.device)
	}
	if wanted.State == wantRetire {
		w.device.unlisten()
		report.Drained = w.device.connected() == 0
		return report
	}
	p.radio.Store(&radio)
	client := w.device.client
	admit := func(app net.Conn) string { return p.admit(client, app) }
	if err := w.device.listen(w.poke, admit); err != nil {
		report.Code = "listen_failed"
	}
	report.Listening = w.device.listener != nil
	if w.outage.matters(status.Self.Online) {
		report.State, report.Code = stateConnecting, "tailscale_unreachable"
	}
	return report
}

// admit asks Tailscale who is calling. Without a clear answer, nobody gets through.
func (p *phonePort) admit(client *local.Client, app net.Conn) string {
	ctx, cancel := context.WithTimeout(context.Background(), askTimeout)
	defer cancel()
	who, err := client.WhoIs(ctx, app.RemoteAddr().String())
	// Read this last, so that a port that closed in the meantime refuses too.
	radio := p.radio.Load()
	if err != nil || radio == nil || who.Node == nil || who.UserProfile == nil {
		return ""
	}
	if who.Node.IsTagged() || who.Node.User != radio.user || who.UserProfile.ID != radio.user {
		return ""
	}
	return radio.id
}

// close says whether an app was connected.
func (p *phonePort) close(d *device) bool {
	p.radio.Store(nil)
	if d == nil {
		return false
	}
	d.unlisten()
	return d.drop()
}
