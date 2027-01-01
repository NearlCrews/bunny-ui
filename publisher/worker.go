package main

import "time"

// worker is the one goroutine that touches a device. It looks every second, and earlier when
// somebody pokes it.
type worker struct {
	wake chan struct{}
	quit chan struct{}
	gone chan struct{}
}

func newWorker() worker {
	return worker{wake: make(chan struct{}, 1), quit: make(chan struct{}), gone: make(chan struct{})}
}

func (w *worker) poke() {
	select {
	case w.wake <- struct{}{}:
	default:
	}
}

// run calls step until it returns true, or stop once the worker must end.
func (w *worker) run(step func() bool, stop func()) {
	defer close(w.gone)
	ticker := time.NewTicker(lookEvery)
	defer ticker.Stop()
	for {
		select {
		case <-w.quit:
			stop()
			return
		case <-w.wake:
		case <-ticker.C:
		}
		if step() {
			return
		}
	}
}

// outage measures how long Tailscale is out of reach.
type outage struct{ since time.Time }

func (o *outage) matters(online bool) bool {
	if online {
		o.since = time.Time{}
	} else if o.since.IsZero() {
		o.since = time.Now()
	}
	return !online && time.Since(o.since) > offlineTime
}
