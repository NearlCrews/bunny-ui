// Command publisher gives each published virtual node a device of its own in the tailnet, and
// one more to the web page if a person asked for it.
//
// It holds the private keys of those devices and nothing else: no database account, no stored
// Tailscale key, and no radio. The keeper in the connectors process says which names to serve,
// the session service speaks to the apps, and the app answers the browsers.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"

	"tailscale.com/envknob"
)

const usage = "use: publisher [serve | health | pack > FILE | unpack < FILE]"

func main() {
	if err := command(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func command(args []string) error {
	state := stateDir(os.Getenv("BUNNY_UI_PUBLISHER_STATE_DIR"))
	if state == "" {
		return errors.New("BUNNY_UI_PUBLISHER_STATE_DIR is not set")
	}
	action := "serve"
	if len(args) > 0 {
		action = args[0]
	}
	if len(args) > 1 {
		return errors.New(usage)
	}
	switch action {
	case "serve":
		return serve(state)
	case "health":
		if !state.alive() {
			return errors.New("the publisher does not work")
		}
		return nil
	case "pack":
		// Let a broken stdout pipe return a write error so pack can clean up.
		signal.Ignore(syscall.SIGPIPE)
		defer signal.Reset(syscall.SIGPIPE)
		return state.pack(os.Stdout)
	case "unpack":
		return state.unpack(os.Stdin)
	}
	return errors.New(usage)
}

func serve(state stateDir) error {
	sockets := os.Getenv("BUNNY_UI_PUBLISHER_DIR")
	if sockets == "" {
		return errors.New("BUNNY_UI_PUBLISHER_DIR is not set")
	}
	lock, err := state.lock()
	if err != nil {
		return err
	}
	defer lock.Close()
	if moved, err := state.moved(); err != nil || moved {
		return errors.Join(err, errMoved)
	}
	prepareLibrary()
	controlURL := os.Getenv("BUNNY_UI_PUBLISHER_CONTROL_URL")
	p, err := newPublisher(state, options{
		controlPath: filepath.Join(sockets, "control.sock"),
		appsPath:    filepath.Join(sockets, "apps.sock"),
		pagePath:    os.Getenv("BUNNY_UI_PUBLISHER_PAGE"),
		log:         logEvent,
		controlURL:  controlURL,
		certificate: simulatedCertificates(controlURL),
	})
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	logEvent("publisher_started")
	p.run(ctx)
	return nil
}

// prepareLibrary settles what the Tailscale library would otherwise decide itself.
func prepareLibrary() {
	// The library writes keys and addresses to its log, and sends that log to Tailscale.
	log.SetOutput(io.Discard)
	envknob.SetNoLogsNoSupport()
	// A key comes only from the keeper.
	os.Unsetenv("TS_AUTHKEY")
	os.Unsetenv("TS_AUTH_KEY")
	// A phone that lost its network says nothing. It must not hold a session for two hours.
	envknob.Setenv("TS_NETSTACK_KEEPALIVE_IDLE", "60s")
	envknob.Setenv("TS_NETSTACK_KEEPALIVE_INTERVAL", "10s")
	// No port of the router is opened for a published name.
	envknob.Setenv("TS_DISABLE_PORTMAPPER", "true")
}

func logEvent(event string, values ...string) {
	line := map[string]string{"event": event}
	for i := 0; i+1 < len(values); i += 2 {
		if values[i+1] != "" {
			line[values[i]] = values[i+1]
		}
	}
	raw, _ := json.Marshal(line)
	fmt.Fprintln(os.Stderr, string(raw))
}
