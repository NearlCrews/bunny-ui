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

const maxMessage = 1 << 20

type wantedName struct {
	ID       string `json:"id"`
	Revision int64  `json:"revision"`
	Label    string `json:"label"`
	State    string `json:"state"`
}

type plan struct {
	Epoch string       `json:"epoch"`
	Names []wantedName `json:"names"`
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
		for _, name := range got.Plan.Names {
			known := name.State == wantOpen || name.State == wantClosed || name.State == wantRetire
			if !validID.MatchString(name.ID) || !validLabel.MatchString(name.Label) || name.Revision < 1 || !known || seen[name.ID] {
				return message{}, errMessage
			}
			seen[name.ID] = true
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
