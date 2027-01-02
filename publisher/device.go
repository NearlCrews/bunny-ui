package main

import (
	"context"
	"io"
	"net"
	"sync"
	"sync/atomic"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnstate"
	"tailscale.com/tsnet"
)

const (
	appPort = ":4403"
	appTag  = "tag:bunnyui"
	// The session service allows far fewer sessions. This only bounds what waits for it.
	maxRelays   = 64
	dialTimeout = 5 * time.Second
	askTimeout  = 5 * time.Second
	// The end of a connection must leave this device before the device itself ends. Otherwise
	// the app waits for an answer that never comes.
	farewell = 500 * time.Millisecond
)

// device is one running Tailscale device, and the connections that apps made to it.
type device struct {
	appsPath  string
	server    *tsnet.Server
	client    *local.Client
	startedAt time.Time
	// withKey says that this run began with a key.
	withKey bool
	// refused says that Tailscale answered the key with an error or with a sign-in page.
	refused atomic.Bool
	// ctx ends with the device.
	ctx    context.Context
	cancel context.CancelFunc

	listener net.Listener
	mu       sync.Mutex
	closed   bool
	relays   map[net.Conn]bool
	running  sync.WaitGroup
}

func startDevice(dir, label, key string, tags []string, options options, wake func()) (*device, error) {
	quiet := func(string, ...any) {}
	server := &tsnet.Server{
		Dir:           dir,
		Hostname:      label,
		AuthKey:       key,
		AdvertiseTags: tags,
		ControlURL:    options.controlURL,
		Logf:          quiet,
		UserLogf:      quiet,
	}
	if err := server.Start(); err != nil {
		server.Close()
		return nil, err
	}
	client, err := server.LocalClient()
	if err != nil {
		server.Close()
		return nil, err
	}
	if options.wrapClient != nil {
		client = options.wrapClient(client)
	}
	ctx, cancel := context.WithCancel(context.Background())
	d := &device{
		appsPath: options.appsPath, server: server, client: client, startedAt: time.Now(),
		withKey: key != "", ctx: ctx, cancel: cancel, relays: map[net.Conn]bool{},
	}
	d.running.Go(func() { d.watch(ctx, wake) })
	return d, nil
}

// watch wakes the name when something changes, so that it does not wait for the next look.
func (d *device) watch(ctx context.Context, wake func()) {
	watcher, err := d.client.WatchIPNBus(ctx, ipn.NotifyInitialState)
	if err != nil {
		return
	}
	defer watcher.Close()
	for {
		notify, err := watcher.Next()
		if err != nil {
			return
		}
		if notify.ErrMessage != nil || (notify.BrowseToURL != nil && *notify.BrowseToURL != "") {
			d.refused.Store(true)
		}
		if notify.State != nil || notify.ErrMessage != nil || notify.BrowseToURL != nil || notify.SelfChange != nil {
			wake()
		}
	}
}

func (d *device) status() (*ipnstate.Status, error) {
	ctx, cancel := context.WithTimeout(context.Background(), askTimeout)
	defer cancel()
	return d.client.StatusWithoutPeers(ctx)
}

// expired says that the sign-in of the device ended by its date, and not by a person.
func expired(status *ipnstate.Status) bool {
	return status.Self != nil && status.Self.KeyExpiry != nil && status.Self.KeyExpiry.Before(time.Now())
}

// listen takes connections of apps. admit names the publication that one belongs to, or nothing
// to refuse it.
func (d *device) listen(wake func(), admit func(app net.Conn) string) error {
	if d.listener != nil {
		return nil
	}
	listener, err := d.server.Listen("tcp", appPort)
	if err != nil {
		return err
	}
	d.listener = listener
	d.running.Go(func() {
		for {
			app, err := listener.Accept()
			if err != nil {
				return
			}
			if !d.add(app) {
				app.Close()
				continue
			}
			d.running.Go(func() {
				if id := admit(app); id != "" {
					d.relay(id, app)
				}
				app.Close()
				d.remove(app)
				wake()
			})
		}
	})
	return nil
}

// unlisten refuses new connections and keeps the present ones.
func (d *device) unlisten() {
	if d.listener != nil {
		d.listener.Close()
		d.listener = nil
	}
}

func (d *device) add(app net.Conn) bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.closed || len(d.relays) >= maxRelays {
		return false
	}
	d.relays[app] = true
	return true
}

func (d *device) remove(app net.Conn) {
	d.mu.Lock()
	defer d.mu.Unlock()
	delete(d.relays, app)
}

func (d *device) connected() int {
	d.mu.Lock()
	defer d.mu.Unlock()
	return len(d.relays)
}

// relay passes one app to the session service, which alone reads what the app sends.
func (d *device) relay(id string, app net.Conn) {
	header, err := proxyHeader(id, app.RemoteAddr(), app.LocalAddr())
	if err != nil {
		return
	}
	service, err := dialOwn(d.appsPath)
	if err != nil {
		return
	}
	defer service.Close()
	service.SetWriteDeadline(time.Now().Add(dialTimeout))
	if _, err := service.Write(header); err != nil {
		return
	}
	service.SetWriteDeadline(time.Time{})
	done := make(chan struct{}, 2)
	pass := func(to, from net.Conn) {
		io.Copy(to, from)
		done <- struct{}{}
	}
	go pass(service, app)
	go pass(app, service)
	// A session has ended when either side has. The other copy ends with the closed sockets.
	<-done
	app.Close()
	service.Close()
	<-done
}

func (d *device) signOut() {
	ctx, cancel := context.WithTimeout(context.Background(), askTimeout)
	defer cancel()
	d.client.Logout(ctx)
}

// drop ends the connections of apps.
func (d *device) drop() bool {
	d.mu.Lock()
	defer d.mu.Unlock()
	for app := range d.relays {
		app.Close()
	}
	return len(d.relays) > 0
}

func (d *device) close() {
	d.unlisten()
	d.mu.Lock()
	d.closed = true
	d.mu.Unlock()
	if d.drop() {
		time.Sleep(farewell)
	}
	d.cancel()
	d.server.Close()
	d.running.Wait()
}
