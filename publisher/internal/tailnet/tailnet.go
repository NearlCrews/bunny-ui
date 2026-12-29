// Package tailnet is a fictional tailnet for tests: the control server that Tailscale uses for
// its own tests, with the parts that BunnyUI depends on added to it. Those are keys for one
// device, names that are taken, devices that are removed or expire, and four API calls.
//
// It is never a part of an image, and it knows no real account.
package tailnet

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/tstest/integration"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
)

const (
	// Domain ends every name of the fictional tailnet.
	Domain = "fictional.ts.net"
	// Tag is the only one that this tailnet accepts, unless it refuses it.
	Tag   = "tag:bunnyui"
	keyID = "kFictional1CNTRL"
	// Token opens the simulated API, and nothing else in the world.
	Token = "tskey-api-" + keyID + "-fictional"
)

// Tailnet is one fictional tailnet. Every method may be called from any goroutine.
type Tailnet struct {
	control *testcontrol.Server
	server  *httptest.Server
	cleanup *noTest

	mu       sync.Mutex
	keys     map[string]bool // an unused key, or a used one
	labels   map[key.NodePublic]string
	removed  map[key.NodePublic]bool
	reserved map[string]bool
	calls    []string
	taken    []net.Conn
	made     int
	refusals map[string]bool // token, tag, key, offline
	phones   map[string]*tsnet.Server
	dir      string
}

// noTest lets a program use a helper that was written for tests.
type noTest struct {
	testing.TB
	cleanups []func()
}

func (t *noTest) Helper()             {}
func (t *noTest) Logf(string, ...any) {}
func (t *noTest) Cleanup(f func())    { t.cleanups = append(t.cleanups, f) }
func (t *noTest) Fatal(args ...any)   { panic(fmt.Sprint(args...)) }
func (t *noTest) Fatalf(format string, args ...any) {
	panic(fmt.Sprintf(format, args...))
}

// interrupt ends the connections of all devices, which then ask again. The control protocol
// takes its connections over from the HTTP server, which therefore cannot close them itself.
func (t *Tailnet) interrupt() {
	t.mu.Lock()
	defer t.mu.Unlock()
	for _, conn := range t.taken {
		conn.Close()
	}
	t.taken = nil
}

func (t *Tailnet) follow(conn net.Conn, state http.ConnState) {
	if state == http.StateHijacked {
		t.mu.Lock()
		defer t.mu.Unlock()
		t.taken = append(t.taken, conn)
	}
}

// Start opens the fictional tailnet on the address, for example "127.0.0.1:0".
func Start(address string) (*Tailnet, error) {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp", address)
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "fictional-tailnet-")
	if err != nil {
		return nil, err
	}
	quiet := func(string, ...any) {}
	t := &Tailnet{
		cleanup: &noTest{}, keys: map[string]bool{}, labels: map[key.NodePublic]string{},
		removed: map[key.NodePublic]bool{}, reserved: map[string]bool{},
		refusals: map[string]bool{}, phones: map[string]*tsnet.Server{}, dir: dir,
	}
	t.control = &testcontrol.Server{
		Logf:             quiet,
		DERPMap:          integration.RunDERPAndSTUN(t.cleanup, quiet, host),
		DNSConfig:        &tailcfg.DNSConfig{Proxied: true},
		MagicDNSDomain:   Domain,
		AllNodesSameUser: true,
		TagOwners:        map[string][]string{Tag: {Tag}},
		ExplicitBaseURL:  "http://" + listener.Addr().String(),
	}
	t.control.MaybeRejectRequest = t.inspect
	mux := http.NewServeMux()
	mux.HandleFunc("/api/v2/", t.api)
	mux.HandleFunc("/simulator/", t.simulator)
	mux.Handle("/", t.control)
	t.server = &httptest.Server{Listener: listener, Config: &http.Server{Handler: mux, ConnState: t.follow}}
	t.server.Start()
	return t, nil
}

// URL is the address of the control server. The API is below /api/v2.
func (t *Tailnet) URL() string { return t.control.ExplicitBaseURL }

// Close ends every phone and the tailnet.
func (t *Tailnet) Close() {
	t.mu.Lock()
	phones := t.phones
	t.phones = map[string]*tsnet.Server{}
	t.mu.Unlock()
	for _, phone := range phones {
		phone.Close()
	}
	t.interrupt()
	for _, clean := range slices.Backward(t.cleanup.cleanups) {
		clean()
	}
	t.server.Close()
	os.RemoveAll(t.dir)
}

// The control server

// inspect sees each request of a device before the control server does. A status other than 0
// is the answer. A registration is answered with status 200 and an error, as Tailscale does.
func (t *Tailnet) inspect(r *http.Request) (int, string, string) {
	raw, err := io.ReadAll(r.Body)
	if err != nil {
		return http.StatusBadRequest, "", "unreadable"
	}
	r.Body = io.NopCloser(bytes.NewReader(raw))
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.refusals["offline"] {
		return http.StatusServiceUnavailable, "", "offline"
	}
	switch r.URL.Path {
	case "/machine/map":
		var request tailcfg.MapRequest
		if json.Unmarshal(raw, &request) == nil && t.removed[request.NodeKey] {
			// A device that was removed learns it from this status.
			return http.StatusNotFound, "", "node not found"
		}
	case "/machine/register":
		var request tailcfg.RegisterRequest
		if err := json.Unmarshal(raw, &request); err != nil {
			return http.StatusBadRequest, "", "unreadable"
		}
		return t.registerLocked(r, &request)
	}
	return 0, "", ""
}

func (t *Tailnet) registerLocked(r *http.Request, request *tailcfg.RegisterRequest) (int, string, string) {
	answer := func(response tailcfg.RegisterResponse) (int, string, string) {
		raw, _ := json.Marshal(response)
		return http.StatusOK, "", string(raw)
	}
	if _, known := t.labels[request.NodeKey]; known && !t.removed[request.NodeKey] {
		return 0, "", ""
	}
	if request.Auth == nil || request.Auth.AuthKey == "" {
		if request.Followup != "" {
			// Nobody ever signs in to a fictional tailnet.
			t.mu.Unlock()
			<-r.Context().Done()
			t.mu.Lock()
		}
		return answer(tailcfg.RegisterResponse{AuthURL: t.URL() + "/a/fictional"})
	}
	unused, known := t.keys[request.Auth.AuthKey]
	if !known || !unused || t.refusals["key"] {
		return answer(tailcfg.RegisterResponse{Error: "invalid key: unable to validate API key"})
	}
	if request.Hostinfo == nil {
		return http.StatusBadRequest, "", "no host information"
	}
	t.keys[request.Auth.AuthKey] = false
	label := t.freeLocked(request.Hostinfo.Hostname)
	t.labels[request.NodeKey] = label
	delete(t.removed, request.NodeKey)
	request.Hostinfo.Hostname = label
	raw, err := json.Marshal(request)
	if err != nil {
		return http.StatusInternalServerError, "", "not encoded"
	}
	r.Body = io.NopCloser(bytes.NewReader(raw))
	return 0, "", ""
}

// freeLocked numbers a name that is taken, and says so to nobody, as Tailscale does.
func (t *Tailnet) freeLocked(wanted string) string {
	taken := func(label string) bool {
		if t.reserved[label] {
			return true
		}
		for node, used := range t.labels {
			if used == label && !t.removed[node] {
				return true
			}
		}
		return false
	}
	label := wanted
	for number := 1; taken(label); number++ {
		label = fmt.Sprintf("%s-%d", wanted, number)
	}
	return label
}

// Device is one device that did not leave.
type Device struct {
	ID    string   `json:"id"`
	Label string   `json:"label"`
	Tags  []string `json:"tags"`
	node  *tailcfg.Node
}

// Devices lists the devices, without the phones.
func (t *Tailnet) Devices() []Device {
	t.mu.Lock()
	defer t.mu.Unlock()
	devices := []Device{}
	for _, node := range t.control.AllNodes() {
		if label, ours := t.labels[node.Key]; ours && !t.removed[node.Key] && len(node.Tags) > 0 {
			devices = append(devices, Device{string(node.StableID), label, node.Tags, node})
		}
	}
	return devices
}

func (t *Tailnet) find(id string) (Device, bool) {
	for _, device := range t.Devices() {
		if device.ID == id || device.Label == id {
			return device, true
		}
	}
	return Device{}, false
}

// Remove deletes a device, as an administrator does in Tailscale. It takes an ID or a label.
func (t *Tailnet) Remove(id string) bool {
	device, found := t.find(id)
	if !found {
		return false
	}
	t.mu.Lock()
	t.removed[device.node.Key] = true
	t.mu.Unlock()
	// The end of its present request makes the device ask again.
	t.interrupt()
	return true
}

// Expire ends the sign-in of a device.
func (t *Tailnet) Expire(id string) bool {
	device, found := t.find(id)
	if found {
		device.node.KeyExpiry = time.Now().Add(-time.Minute)
		t.control.UpdateNode(device.node)
	}
	return found
}

// Rename gives a device another name, as an administrator can.
func (t *Tailnet) Rename(id, label string) bool {
	device, found := t.find(id)
	if found {
		t.mu.Lock()
		t.labels[device.node.Key] = label
		t.mu.Unlock()
		device.node.Name = label + "." + Domain + "."
		t.control.UpdateNode(device.node)
	}
	return found
}

// Reserve lets a device of someone else have the name.
func (t *Tailnet) Reserve(label string) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.reserved[label] = true
}

// Refuse turns one failure on or off: token, tag, key, or offline.
func (t *Tailnet) Refuse(what string, on bool) {
	t.mu.Lock()
	t.refusals[what] = on
	t.mu.Unlock()
	if what == "offline" && on {
		t.interrupt()
	}
}

// Calls lists every request to the API, without the token.
func (t *Tailnet) Calls() []string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return slices.Clone(t.calls)
}

// Key makes a key for one device.
func (t *Tailnet) Key() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.keyLocked()
}

func (t *Tailnet) keyLocked() string {
	t.made++
	made := fmt.Sprintf("tskey-auth-kJoin%dCNTRL-fictional", t.made)
	t.keys[made] = true
	return made
}

// The API

func (t *Tailnet) api(w http.ResponseWriter, r *http.Request) {
	path := strings.TrimPrefix(r.URL.Path, "/api/v2")
	t.mu.Lock()
	t.calls = append(t.calls, r.Method+" "+path)
	offline, refused, tag := t.refusals["offline"], t.refusals["token"], t.refusals["tag"]
	t.mu.Unlock()
	id := path[strings.LastIndex(path, "/")+1:]
	switch {
	case offline:
		reply(w, http.StatusServiceUnavailable, nil)
	case refused || r.Header.Get("Authorization") != "Bearer "+Token:
		reply(w, http.StatusUnauthorized, map[string]any{"message": "API token invalid"})
	case r.Method == http.MethodGet && path == "/tailnet/-/keys/"+keyID:
		expires := time.Now().Add(80 * 24 * time.Hour).UTC().Format(time.RFC3339)
		reply(w, http.StatusOK, map[string]any{"id": keyID, "expires": expires})
	case r.Method == http.MethodPost && path == "/tailnet/-/keys":
		if tag {
			message := "requested tags [" + Tag + "] are invalid or not permitted"
			reply(w, http.StatusBadRequest, map[string]any{"message": message})
			return
		}
		reply(w, http.StatusOK, map[string]any{"id": "kJoin", "key": t.Key()})
	case r.Method == http.MethodGet && path == "/device/"+id:
		device, found := t.find(id)
		if !found {
			reply(w, http.StatusNotFound, map[string]any{"message": "no device"})
			return
		}
		reply(w, http.StatusOK, map[string]any{
			"nodeId": device.ID, "name": device.Label + "." + Domain, "tags": device.Tags,
		})
	case r.Method == http.MethodDelete && path == "/device/"+id:
		if !t.Remove(id) {
			reply(w, http.StatusNotFound, map[string]any{"message": "no device"})
			return
		}
		reply(w, http.StatusOK, nil)
	default:
		reply(w, http.StatusNotFound, map[string]any{"message": "not simulated"})
	}
}

func reply(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	if body != nil {
		json.NewEncoder(w).Encode(body)
	}
}

// Phones

// Dial connects from a phone of the fictional tailnet. Each phone is a device of its own.
func (t *Tailnet) Dial(ctx context.Context, phone, label string) (net.Conn, error) {
	server, err := t.phone(phone)
	if err != nil {
		return nil, err
	}
	if _, err := server.Up(ctx); err != nil {
		return nil, err
	}
	device, found := t.find(label)
	if !found {
		return nil, errors.New("no such name")
	}
	return server.Dial(ctx, "tcp", net.JoinHostPort(device.node.Addresses[0].Addr().String(), "4403"))
}

// Address is where a phone's connections come from, once it has one.
func (t *Tailnet) Address(phone string) string {
	server, err := t.phone(phone)
	if err != nil {
		return ""
	}
	four, _ := server.TailscaleIPs()
	return four.String()
}

func (t *Tailnet) phone(name string) (*tsnet.Server, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if server := t.phones[name]; server != nil {
		return server, nil
	}
	quiet := func(string, ...any) {}
	server := &tsnet.Server{
		Dir: t.dir + "/" + name, Hostname: name, AuthKey: t.keyLocked(), ControlURL: t.URL(),
		Logf: quiet, UserLogf: quiet,
	}
	if err := os.MkdirAll(server.Dir, 0o700); err != nil {
		return nil, err
	}
	t.phones[name] = server
	return server, nil
}

// The simulator's own controls, for tests in another language

func (t *Tailnet) simulator(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	id := query.Get("name")
	found := true
	switch strings.TrimPrefix(r.URL.Path, "/simulator/") {
	case "devices":
		reply(w, http.StatusOK, t.Devices())
		return
	case "calls":
		reply(w, http.StatusOK, t.Calls())
		return
	case "remove":
		found = t.Remove(id)
	case "expire":
		found = t.Expire(id)
	case "rename":
		found = t.Rename(id, query.Get("to"))
	case "reserve":
		t.Reserve(id)
	case "refuse":
		t.Refuse(query.Get("what"), query.Get("on") == "true")
	case "dial":
		port, err := t.door(r.Context(), query.Get("phone"), id)
		if err != nil {
			reply(w, http.StatusBadGateway, map[string]any{"message": err.Error()})
			return
		}
		reply(w, http.StatusOK, map[string]any{"port": port, "address": t.Address(query.Get("phone"))})
		return
	default:
		found = false
	}
	if !found {
		reply(w, http.StatusNotFound, nil)
		return
	}
	reply(w, http.StatusOK, map[string]any{})
}

// door connects a phone to a name, and opens a local port for the one program that uses it.
func (t *Tailnet) door(ctx context.Context, phone, label string) (int, error) {
	far, err := t.Dial(ctx, phone, label)
	if err != nil {
		return 0, err
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		far.Close()
		return 0, err
	}
	go func() {
		defer far.Close()
		defer listener.Close()
		listener.(*net.TCPListener).SetDeadline(time.Now().Add(30 * time.Second))
		near, err := listener.Accept()
		if err != nil {
			return
		}
		defer near.Close()
		done := make(chan struct{}, 2)
		pass := func(to, from net.Conn) {
			io.Copy(to, from)
			done <- struct{}{}
		}
		go pass(far, near)
		go pass(near, far)
		<-done
	}()
	return listener.Addr().(*net.TCPAddr).Port, nil
}
