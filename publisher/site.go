package main

import (
	"context"
	"crypto/tls"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/netip"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const (
	pagePort     = ":443"
	maxBrowsers  = 128
	maxStreams   = 100
	headerTime   = 10 * time.Second
	idleTime     = 2 * time.Minute
	maxHeader    = 32 << 10
	startingText = "BunnyUI is starting."
)

// site answers the browsers of the tailnet. The encryption ends here, and the app gets each
// request through a private socket. It sees only who asked, and signs people in itself.
type site struct {
	pagePath     string
	certificates certificates
	name         atomic.Pointer[string]
	listener     *limitedListener
	server       *http.Server
}

func (s *site) open(d *device) error {
	if s.server != nil {
		return nil
	}
	// Listen accepts only devices of the tailnet, also if its policy allows Funnel.
	listener, err := d.server.Listen("tcp", pagePort)
	if err != nil {
		return err
	}
	limited := &limitedListener{Listener: listener}
	server := &http.Server{
		Handler: s.handler(),
		TLSConfig: &tls.Config{
			MinVersion:     tls.VersionTLS12,
			GetCertificate: s.certificates.get,
		},
		ReadHeaderTimeout: headerTime,
		IdleTimeout:       idleTime,
		MaxHeaderBytes:    maxHeader,
		HTTP2:             &http.HTTP2Config{MaxConcurrentStreams: maxStreams},
		ErrorLog:          log.New(io.Discard, "", 0),
	}
	s.listener, s.server = limited, server
	d.running.Go(func() { server.ServeTLS(limited, "", "") })
	return nil
}

func (s *site) handler() http.Handler {
	proxy := &httputil.ReverseProxy{
		Rewrite: s.rewrite,
		Transport: &http.Transport{
			DialContext: func(context.Context, string, string) (net.Conn, error) {
				return dialOwn(s.pagePath)
			},
			// The app restarts under its clients, and a stored connection would then fail.
			DisableKeepAlives:  true,
			DisableCompression: true,
		},
		ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
			w.Header().Set("Cache-Control", "no-store")
			http.Error(w, startingText, http.StatusBadGateway)
		},
		ErrorLog: log.New(io.Discard, "", 0),
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Another name that leads here could be a trick of a page that wants our cookies.
		name := s.name.Load()
		if name == nil || !strings.EqualFold(strings.TrimSuffix(r.Host, pagePort), *name) {
			http.Error(w, "This address is not BunnyUI.", http.StatusMisdirectedRequest)
			return
		}
		proxy.ServeHTTP(w, r)
	})
}

// rewrite tells the app where the request comes from. Only the connection knows that, so
// everything that the browser says about it goes.
func (s *site) rewrite(r *httputil.ProxyRequest) {
	r.Out.URL.Scheme, r.Out.URL.Host = "http", "bunnyui"
	r.Out.Host = *s.name.Load()
	for header := range r.Out.Header {
		if aboutOrigin(header) {
			delete(r.Out.Header, header)
		}
	}
	if from, err := netip.ParseAddrPort(r.In.RemoteAddr); err == nil {
		r.Out.Header.Set("X-Forwarded-For", from.Addr().Unmap().String())
	}
}

func aboutOrigin(header string) bool {
	header = strings.ReplaceAll(strings.ToLower(header), "_", "-")
	for _, start := range []string{"x-forwarded", "tailscale-"} {
		if strings.HasPrefix(header, start) {
			return true
		}
	}
	switch header {
	case "forwarded", "x-real-ip", "x-client-ip", "true-client-ip":
		return true
	}
	return false
}

func (s *site) close() {
	if s.server == nil {
		return
	}
	some := s.listener.open.Load() > 0
	s.server.Close()
	s.listener.Close()
	if some {
		time.Sleep(farewell)
	}
	s.server, s.listener = nil, nil
}

// limitedListener closes what is above the limit at once, so that one device cannot make the
// others wait forever.
type limitedListener struct {
	net.Listener
	open atomic.Int64
}

func (l *limitedListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		if l.open.Add(1) > maxBrowsers {
			l.open.Add(-1)
			conn.Close()
			continue
		}
		return &limitedConn{Conn: conn, left: sync.OnceFunc(func() { l.open.Add(-1) })}, nil
	}
}

type limitedConn struct {
	net.Conn
	left func()
}

func (c *limitedConn) Close() error {
	defer c.left()
	return c.Conn.Close()
}
