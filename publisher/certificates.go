package main

import (
	"context"
	"crypto/tls"
	"errors"
	"io"
	"net/http"
	"net/url"
	"sync"
	"time"

	"tailscale.com/client/local"
)

const (
	// Let's Encrypt answers through Tailscale, and that can take a minute.
	certificateTimeout = 3 * time.Minute
	// The Tailscale library renews a certificate early, when somebody asks for it again.
	certificateCheck = time.Hour
)

// Let's Encrypt limits how often a name may ask, so a failure waits longer each time.
var certificateWaits = []time.Duration{time.Minute, 5 * time.Minute, 15 * time.Minute, time.Hour}

type certificateSource func(ctx context.Context, name string) (certificate, key []byte, err error)

// certificates keeps the certificate of one name ready, so that no visitor waits for it.
type certificates struct {
	source certificateSource

	mu       sync.Mutex
	name     string
	current  *tls.Certificate
	asking   bool
	failures int
	next     time.Time
}

// look asks for the certificate when it is time. It returns whether there is a valid one, and
// after a failure when the next try happens.
func (c *certificates) look(ctx context.Context, name string, start func(func()), wake func()) (bool, time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.name != name {
		c.name, c.current, c.failures, c.next = name, nil, 0, time.Time{}
	}
	if !c.asking && !time.Now().Before(c.next) {
		c.asking = true
		start(func() {
			c.ask(ctx, name)
			wake()
		})
	}
	valid := c.current != nil && time.Now().Before(c.current.Leaf.NotAfter)
	if c.failures == 0 {
		return valid, time.Time{}
	}
	return valid, c.next
}

func (c *certificates) ask(ctx context.Context, name string) {
	ctx, cancel := context.WithTimeout(ctx, certificateTimeout)
	defer cancel()
	certificate, key, err := c.source(ctx, name)
	var pair tls.Certificate
	if err == nil {
		pair, err = tls.X509KeyPair(certificate, key)
	}
	if err == nil {
		err = pair.Leaf.VerifyHostname(name)
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.asking = false
	if c.name != name {
		return
	}
	if err == nil {
		c.current, c.failures, c.next = &pair, 0, time.Now().Add(certificateCheck)
		return
	}
	wait := certificateWaits[min(c.failures, len(certificateWaits)-1)]
	if limit, limited := local.RateLimitRetryAfter(err); limited {
		wait = max(wait, limit)
	}
	c.failures, c.next = c.failures+1, time.Now().Add(wait)
}

// get answers one handshake. Another name than ours gets no certificate.
func (c *certificates) get(hello *tls.ClientHelloInfo) (*tls.Certificate, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.current == nil || hello.ServerName != c.name {
		return nil, errors.New("no certificate for this name")
	}
	return c.current, nil
}

// simulatedCertificates asks the fictional tailnet, because Let's Encrypt does not know it.
// It is nil for the real Tailscale.
func simulatedCertificates(controlURL string) certificateSource {
	if controlURL == "" {
		return nil
	}
	return func(ctx context.Context, name string) ([]byte, []byte, error) {
		address := controlURL + "/simulator/certificate?name=" + url.QueryEscape(name)
		request, err := http.NewRequestWithContext(ctx, http.MethodGet, address, nil)
		if err != nil {
			return nil, nil, err
		}
		answer, err := http.DefaultClient.Do(request)
		if err != nil {
			return nil, nil, err
		}
		defer answer.Body.Close()
		if answer.StatusCode != http.StatusOK {
			return nil, nil, errors.New(answer.Status)
		}
		// One text holds both, and each reader takes its part.
		both, err := io.ReadAll(answer.Body)
		return both, both, err
	}
}
