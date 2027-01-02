package tailnet

import (
	"errors"
	"net"
	"os"
	"path/filepath"
	"testing"
)

func TestFailureToCreateStateReleasesTheAddress(t *testing.T) {
	probe, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := probe.Addr().String()
	probe.Close()
	t.Setenv("TMPDIR", filepath.Join(t.TempDir(), "missing"))
	if _, err := Start(address); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("expected a missing directory, got %v", err)
	}
	listener, err := net.Listen("tcp", address)
	if err != nil {
		t.Fatal(err)
	}
	listener.Close()
}
