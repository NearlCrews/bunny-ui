package tailnet

import (
	"errors"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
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

func TestADeviceThatSignsInAgainIsListedOnce(t *testing.T) {
	tailnet, err := Start("127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer tailnet.Close()
	// The server takes its first entry only this way, or from a real device.
	tailnet.control.AddFakeNode()
	address := netip.MustParsePrefix("100.64.0.1/32")
	phone, before, after := key.NewNode().Public(), key.NewNode().Public(), key.NewNode().Public()
	tailnet.control.UpdateNode(&tailcfg.Node{
		ID: 1, StableID: "device", Key: before, Name: "bunnyui", Addresses: []netip.Prefix{address},
	})
	tailnet.control.UpdateNode(&tailcfg.Node{
		ID: 2, StableID: "phone", Key: phone, Name: "phone", Hostinfo: (&tailcfg.Hostinfo{}).View(),
	})
	tailnet.moveLocked(before, after)
	seen, err := tailnet.control.MapResponse(&tailcfg.MapRequest{NodeKey: phone})
	if err != nil {
		t.Fatal(err)
	}
	ids, listed := map[tailcfg.NodeID]bool{}, []key.NodePublic{}
	for _, peer := range seen.Peers {
		if ids[peer.ID] {
			t.Errorf("two devices have the ID %d", peer.ID)
		}
		ids[peer.ID] = true
		if slices.Contains(peer.Addresses, address) {
			listed = append(listed, peer.Key)
		}
	}
	if !slices.Equal(listed, []key.NodePublic{after}) {
		t.Errorf("the address leads to %v instead of %v", listed, after)
	}
}
