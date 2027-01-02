package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"regexp"
	"syscall"
)

// The messages on the control socket, one JSON object on each line. The keeper in the
// connectors process is the other end: backend/src/bunnyui/runtime/publication_keeper.py.

// What the keeper wants for one name.
const (
	wantOpen   = "open"
	wantClosed = "closed"
	wantRetire = "retire"
)

// What this program observes about one name.
const (
	stateOff        = "off"
	stateWaiting    = "waiting_for_key"
	stateConnecting = "connecting"
	stateConnected  = "connected"
	stateExpired    = "expired"
	stateRemoved    = "removed"
)

// Why the port of the apps stays closed on the name of the web page.
const (
	phoneNotConnected = "web_name_not_connected"
	phoneOther        = "other_account"
	phoneTagged       = "tagged"
)

// What this program observes about the name of the web page, besides off and connecting.
const (
	stateSignIn        = "sign_in"
	stateApproval      = "waiting_for_approval"
	stateNeedsAdmin    = "needs_approval"
	stateNoMagicDNS    = "no_magic_dns"
	stateNoHTTPS       = "no_https"
	stateNoCertificate = "no_certificate"
	stateReady         = "ready"
)

// webID is the fixed name of the directory for the web page, so that an older database finds
// the same device again.
const webID = "web"

const maxMessage = 1 << 20

type wantedName struct {
	ID       string `json:"id"`
	Revision int64  `json:"revision"`
	Label    string `json:"label"`
	State    string `json:"state"`
}

// wantedWeb is the name of the web page. SignIn is the number of the last press that asked for
// a sign-in, and 0 if none counts any more. Nothing else starts a sign-in.
type wantedWeb struct {
	Revision int64  `json:"revision"`
	Label    string `json:"label"`
	State    string `json:"state"`
	SignIn   int64  `json:"sign_in"`
	// Phone is the one radio that apps reach through this name.
	Phone *wantedPhone `json:"phone,omitempty"`
}

// wantedPhone opens the port of the apps for one account, which a person confirmed.
type wantedPhone struct {
	ID       string `json:"id"`
	Revision int64  `json:"revision"`
	State    string `json:"state"`
	Account  string `json:"account"`
}

type plan struct {
	Epoch string       `json:"epoch"`
	Names []wantedName `json:"names"`
	Web   *wantedWeb   `json:"web,omitempty"`
}

type joinKey struct {
	ID       string `json:"id"`
	Revision int64  `json:"revision"`
	Key      string `json:"key"`
}

type forgetName struct {
	ID string `json:"id"`
}

type message struct {
	Plan   *plan       `json:"plan"`
	Key    *joinKey    `json:"key"`
	Forget *forgetName `json:"forget"`
}

type nameReport struct {
	ID          string `json:"id"`
	Revision    int64  `json:"revision"`
	State       string `json:"state"`
	Code        string `json:"code,omitempty"`
	FullName    string `json:"full_name,omitempty"`
	DeviceID    string `json:"device_id,omitempty"`
	Listening   bool   `json:"listening"`
	NeedsKey    bool   `json:"needs_key"`
	Drained     bool   `json:"drained"`
	KeyReceived string `json:"key_received,omitempty"`
}

type webReport struct {
	Revision int64  `json:"revision"`
	State    string `json:"state"`
	Code     string `json:"code,omitempty"`
	FullName string `json:"full_name,omitempty"`
	// SignInURL adds BunnyUI to the network of whoever opens it, so no log may have it.
	SignInURL string `json:"sign_in_url,omitempty"`
	ExpiresAt string `json:"expires_at,omitempty"`
	RetryAt   string `json:"retry_at,omitempty"`
	// Account is the one that approved this device.
	Account string `json:"account,omitempty"`
	// Fresh says that Tailscale has no device of this name yet, so leaving ends nothing.
	Fresh   bool `json:"fresh,omitempty"`
	Removed bool `json:"removed,omitempty"`
}

type reports struct {
	Names []nameReport `json:"names"`
	Web   *webReport   `json:"web,omitempty"`
}

var (
	// An ID becomes a directory name, so nothing else may pass.
	validID    = regexp.MustCompile(`^[A-Za-z0-9-]{1,36}$`)
	validLabel = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`)
	errMessage = errors.New("the keeper sent something that this version does not understand")
)

func readMessage(line []byte) (message, error) {
	var got message
	if err := json.Unmarshal(line, &got); err != nil {
		// The error of the decoder could quote a key.
		return message{}, errMessage
	}
	switch {
	case got.Plan != nil && got.Key == nil && got.Forget == nil:
		if got.Plan.Epoch == "" || got.Plan.Names == nil {
			return message{}, errMessage
		}
		seen := map[string]bool{}
		follows := func(id, state string, revision int64) bool {
			known := state == wantOpen || state == wantClosed || state == wantRetire
			good := known && id != webID && validID.MatchString(id) && revision >= 1 && !seen[id]
			seen[id] = true
			return good
		}
		for _, name := range got.Plan.Names {
			if !follows(name.ID, name.State, name.Revision) || !validLabel.MatchString(name.Label) {
				return message{}, errMessage
			}
		}
		if web := got.Plan.Web; web != nil {
			known := web.State == wantOpen || web.State == wantRetire
			if !validLabel.MatchString(web.Label) || web.Revision < 1 || web.SignIn < 0 || !known {
				return message{}, errMessage
			}
			if phone := web.Phone; phone != nil && (!follows(phone.ID, phone.State, phone.Revision) || phone.Account == "") {
				return message{}, errMessage
			}
		}
	case got.Key != nil && got.Plan == nil && got.Forget == nil:
		if !validID.MatchString(got.Key.ID) || got.Key.Revision < 1 || got.Key.Key == "" {
			return message{}, errMessage
		}
	case got.Forget != nil && got.Plan == nil && got.Key == nil:
		if !validID.MatchString(got.Forget.ID) {
			return message{}, errMessage
		}
	default:
		return message{}, errMessage
	}
	return got, nil
}

// dialOwn connects to a socket of this user. The directory is private already, and this
// check holds even when its permissions changed.
func dialOwn(path string) (*net.UnixConn, error) {
	conn, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		return nil, err
	}
	raw, err := conn.SyscallConn()
	if err != nil {
		conn.Close()
		return nil, err
	}
	var peer *syscall.Ucred
	var peerErr error
	err = raw.Control(func(fd uintptr) {
		peer, peerErr = syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
	})
	if err = errors.Join(err, peerErr); err == nil && int(peer.Uid) != syscall.Getuid() {
		err = fmt.Errorf("the socket belongs to another user")
	}
	if err != nil {
		conn.Close()
		return nil, err
	}
	return conn, nil
}
