package main

import (
	"bufio"
	"context"
	"encoding/json"
	"net"
	"sync"
	"time"

	"tailscale.com/client/local"
)

const (
	reportEvery = 5 * time.Second
	dialAgain   = time.Second
)

type options struct {
	controlPath string
	appsPath    string
	// pagePath is where the app answers the browsers that this program passes on.
	pagePath string
	log      func(event string, values ...string)
	// Only tests set these. They are empty for the real Tailscale.
	wrapClient  func(*local.Client) *local.Client
	controlURL  string
	certificate certificateSource
	signInTime  time.Duration
	renameTime  time.Duration
}

// publisher follows the plan of the keeper. Without the keeper, it keeps the last plan.
type publisher struct {
	state   stateDir
	options options
	changed chan struct{}

	mu    sync.Mutex
	names map[string]*name
	web   *webName
}

func newPublisher(state stateDir, options options) (*publisher, error) {
	p := &publisher{state: state, options: options, changed: make(chan struct{}, 1), names: map[string]*name{}}
	ids, err := state.ids()
	if err != nil {
		return nil, err
	}
	if p.web, err = newWebName(state.path("names", webID), options, p.change); err != nil {
		// Without what it remembers, this name needs a new sign-in. The others go on.
		options.log("name_unreadable", "publication", webID)
	}
	for _, id := range ids {
		if id == webID {
			continue
		}
		if err := p.addLocked(id); err != nil {
			// The others must not wait for one damaged file.
			options.log("name_unreadable", "publication", id)
		}
	}
	return p, nil
}

func (p *publisher) addLocked(id string) error {
	n, err := newName(id, p.state.path("names", id), p.options, p.change)
	if err != nil {
		return err
	}
	p.names[id] = n
	go func() {
		<-n.gone
		p.mu.Lock()
		defer p.mu.Unlock()
		if p.names[id] == n {
			delete(p.names, id)
		}
	}()
	return nil
}

func (p *publisher) change() {
	select {
	case p.changed <- struct{}{}:
	default:
	}
}

func (p *publisher) run(ctx context.Context) {
	var link sync.WaitGroup
	link.Go(func() {
		for ctx.Err() == nil {
			if conn, err := dialOwn(p.options.controlPath); err == nil {
				p.talk(ctx, conn)
			}
			pause(ctx, dialAgain)
		}
	})
	for ctx.Err() == nil {
		if err := p.state.touch(); err != nil {
			p.options.log("state_not_writable")
		}
		pause(ctx, reportEvery)
	}
	link.Wait()
	p.close()
}

func pause(ctx context.Context, period time.Duration) {
	select {
	case <-ctx.Done():
	case <-time.After(period):
	}
}

func (p *publisher) close() {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, n := range p.names {
		close(n.quit)
	}
	close(p.web.quit)
	<-p.web.gone
	for _, n := range p.names {
		<-n.gone
	}
}

// talk serves one connection to the keeper, until either side ends it.
func (p *publisher) talk(ctx context.Context, conn net.Conn) {
	ctx, cancel := context.WithCancel(ctx)
	var reader sync.WaitGroup
	defer reader.Wait()
	defer conn.Close()
	defer cancel()
	reader.Go(func() {
		defer cancel()
		lines := bufio.NewScanner(conn)
		lines.Buffer(nil, maxMessage)
		for lines.Scan() {
			got, err := readMessage(lines.Bytes())
			if err != nil {
				p.options.log("message_refused")
				return
			}
			p.handle(got)
		}
	})
	for {
		conn.SetWriteDeadline(time.Now().Add(reportEvery))
		if json.NewEncoder(conn).Encode(p.reports()) != nil {
			return
		}
		select {
		case <-ctx.Done():
			return
		case <-p.changed:
		case <-time.After(reportEvery):
		}
	}
}

func (p *publisher) reports() reports {
	p.mu.Lock()
	defer p.mu.Unlock()
	all := reports{Names: []nameReport{}, Web: p.web.current()}
	for _, n := range p.names {
		if report, known := n.current(); known {
			all.Names = append(all.Names, report)
		}
	}
	if report, known := p.web.phone.current(); known {
		all.Names = append(all.Names, report)
	}
	return all
}

func (p *publisher) handle(got message) {
	p.mu.Lock()
	defer p.mu.Unlock()
	switch {
	case got.Plan != nil:
		planned := map[string]bool{}
		for _, wanted := range got.Plan.Names {
			planned[wanted.ID] = true
			if p.names[wanted.ID] == nil {
				if err := p.addLocked(wanted.ID); err != nil {
					p.options.log("name_unreadable", "publication", wanted.ID)
					continue
				}
			}
			p.names[wanted.ID].follow(wanted, got.Plan.Epoch)
		}
		for id, n := range p.names {
			if !planned[id] {
				n.leave(got.Plan.Epoch)
			}
		}
		p.web.follow(got.Plan.Web, got.Plan.Epoch)
	case got.Key != nil:
		if n := p.names[got.Key.ID]; n != nil {
			n.useKey(*got.Key)
		}
	case got.Forget != nil:
		if n := p.names[got.Forget.ID]; n != nil {
			n.forget()
		}
	}
}
