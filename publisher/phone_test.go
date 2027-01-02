package main

import (
	"context"
	"errors"
	"net"
	"net/http"
	"strings"
	"testing"

	"bunnyui/publisher/internal/tailnet"
	"tailscale.com/client/local"
)

const radio = "fictional-radio"

// askPhone sends a plan with the port of the apps for one account.
func (b *bench) askPhone(revision int64, state, account string) {
	b.t.Helper()
	phone := &wantedPhone{ID: radio, Revision: revision, State: state, Account: account}
	b.sendWeb("db", wantedWeb{Revision: 1, Label: "bunnyui", State: wantOpen, SignIn: 1, Phone: phone})
}

func (b *bench) phoneIs(state, code string, open bool, revision int64) nameReport {
	b.t.Helper()
	return b.sees(radio, "is "+state+" "+code, func(r nameReport) bool {
		return r.State == state && r.Code == code && r.Listening == open && r.Revision == revision
	})
}

// refused says that no byte comes back, whether the port is closed or hangs up.
func (b *bench) refused(phone string) {
	b.t.Helper()
	conn, err := b.dial(phone, "bunnyui")
	if err != nil {
		return
	}
	conn.Write([]byte("hello"))
	if !ended(conn) {
		b.t.Fatalf("%s got through", phone)
	}
}

func TestThePhonePortIsOnlyForTheAccountThatApprovedBunnyUI(t *testing.T) {
	b := newBench(t)
	b.app(func(w http.ResponseWriter, _ *http.Request) { w.Write([]byte("page")) })
	account := b.ready().Account
	b.refused("phone")

	b.askPhone(1, wantOpen, account)
	got := b.phoneIs(stateConnected, "", true, 1)
	if got.FullName != page || got.DeviceID != "" || got.NeedsKey {
		t.Fatalf("unexpected report: %+v", got)
	}
	conn := b.connect("phone", "bunnyui")
	b.refused(tailnet.Stranger)
	b.mu.Lock()
	headers := b.headers
	b.mu.Unlock()
	if len(headers) != 1 || !strings.Contains(headers[0], radio) {
		t.Fatalf("unexpected headers: %q", headers)
	}

	// A device with a tag belongs to nobody, whoever added it.
	b.connect("tablet", "bunnyui")
	b.tailnet.Retag("tablet", tailnet.Tag)
	b.until("a tagged device is refused", func() bool {
		late, err := b.dial("tablet", "bunnyui")
		if err != nil {
			return true
		}
		late.Write([]byte("hello"))
		return ended(late)
	})
	b.echoes(conn)

	// Only this port closes, and it ends what is connected.
	b.askPhone(2, wantClosed, account)
	b.phoneIs(stateOff, "", false, 2)
	if !ended(conn) {
		t.Fatal("the app stayed connected")
	}
	b.refused("phone")
	answer, err := b.browser("phone").Get("https://" + page)
	if err != nil || answer.StatusCode != http.StatusOK {
		t.Fatalf("the page stopped: %v %v", answer, err)
	}
	answer.Body.Close()
}

func TestUnreadableStatusClosesThePhonePort(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	account := b.ready().Account
	b.askPhone(1, wantOpen, account)
	b.phoneIs(stateConnected, "", true, 1)
	conn := b.connect("phone", "bunnyui")

	b.failPath.Store("/localapi/v0/status")
	b.askPhone(2, wantOpen, account)
	got := b.sees(radio, "has checked again", func(r nameReport) bool { return r.Revision == 2 })
	if got.Listening || !got.Drained || got.Code != phoneNotConnected || !ended(conn) {
		t.Fatalf("lost status but kept access: %+v", got)
	}
	b.refused("phone")
	b.failPath.Store("")
	b.phoneIs(stateConnected, "", true, 2)
	b.connect("phone", "bunnyui")
}

func TestATagOnBunnyUIClosesThePhonePort(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	account := b.ready().Account
	b.askPhone(1, wantOpen, account)
	b.phoneIs(stateConnected, "", true, 1)
	conn := b.connect("phone", "bunnyui")

	b.tailnet.Retag("bunnyui", tailnet.Tag)
	b.phoneIs(stateConnected, phoneTagged, false, 1)
	if !ended(conn) {
		t.Fatal("the app stayed connected")
	}
	if got := b.webIs(stateReady, ""); got.Account != "" {
		t.Fatalf("a tagged device has an account: %+v", got)
	}
	b.tailnet.Retag("bunnyui")
	b.phoneIs(stateConnected, "", true, 1)
}

func TestAnotherAccountThatApprovesBunnyUIKeepsThePhonePortClosed(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	first := b.ready().Account
	b.askPhone(1, wantOpen, first)
	b.phoneIs(stateConnected, "", true, 1)
	b.connect("phone", "bunnyui")
	b.refused(tailnet.Stranger)

	b.tailnet.Expire("bunnyui")
	b.webIs(stateSignIn, stateExpired)
	b.phoneIs(stateConnecting, phoneNotConnected, false, 1)
	phone := &wantedPhone{ID: radio, Revision: 1, State: wantOpen, Account: first}
	b.sendWeb("db", wantedWeb{Revision: 2, Label: "bunnyui", State: wantOpen, SignIn: 2, Phone: phone})
	if !b.tailnet.ApproveAsStranger(b.link()) {
		t.Fatal("nobody knows the link")
	}
	second := b.seesWeb("is ready for another account", func(r webReport) bool {
		return r.State == stateReady && r.Account != first
	}).Account
	b.phoneIs(stateConnected, phoneOther, false, 1)
	b.refused("phone")
	b.refused(tailnet.Stranger)

	// A person confirms the other account, and then the first one is the stranger.
	phone = &wantedPhone{ID: radio, Revision: 2, State: wantOpen, Account: second}
	b.sendWeb("db", wantedWeb{Revision: 2, Label: "bunnyui", State: wantOpen, SignIn: 2, Phone: phone})
	b.phoneIs(stateConnected, "", true, 2)
	b.connect(tailnet.Stranger, "bunnyui")
	b.refused("phone")
}

func TestThePhonePortLetsAppsFinishAndKeepsTheName(t *testing.T) {
	b := newBench(t)
	b.app(func(http.ResponseWriter, *http.Request) {})
	account := b.ready().Account
	b.askPhone(1, wantOpen, account)
	b.phoneIs(stateConnected, "", true, 1)
	conn := b.connect("phone", "bunnyui")

	b.askPhone(2, wantRetire, account)
	if got := b.phoneIs(stateConnected, "", false, 2); got.Drained {
		t.Fatalf("an app is still connected: %+v", got)
	}
	b.echoes(conn)
	b.refused("phone")
	conn.Close()
	b.sees(radio, "is drained", func(r nameReport) bool { return r.Drained })

	b.askWeb("db", "bunnyui", 1, 1)
	b.until("the port leaves the report", func() bool { return b.report(radio).ID == "" })
	b.webIs(stateReady, "")
	if devices := b.tailnet.Devices(); len(devices) != 1 {
		t.Fatalf("unexpected devices: %+v", devices)
	}

	// The port goes with the name.
	b.askPhone(3, wantOpen, account)
	b.phoneIs(stateConnected, "", true, 3)
	conn = b.connect("phone", "bunnyui")
	b.sendWeb("db", wantedWeb{Revision: 2, Label: "bunnyui", State: wantRetire})
	if !ended(conn) {
		t.Fatal("the app stayed connected")
	}
}

type caller struct{ net.Conn }

func (caller) RemoteAddr() net.Addr { return &net.TCPAddr{IP: net.IPv4(100, 64, 0, 9), Port: 1} }

func TestNobodyGetsThroughWhenTailscaleDoesNotSayWhoIsCalling(t *testing.T) {
	silent := &local.Client{Dial: func(context.Context, string, string) (net.Conn, error) {
		return nil, errors.New("no answer")
	}}
	port := &phonePort{}
	port.radio.Store(&phoneRadio{id: radio})
	if id := port.admit(silent, caller{}); id != "" {
		t.Fatalf("admitted to %s", id)
	}
}
