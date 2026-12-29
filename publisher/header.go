package main

import (
	"encoding/binary"
	"errors"
	"net"
	"net/netip"
)

// The first bytes of each connection to the session service: version 2 of the PROXY protocol,
// with the publication ID in the first type that the protocol leaves to its users. The reader
// is backend/src/bunnyui/runtime/publication_header.py.
// https://www.haproxy.org/download/3.2/doc/proxy-protocol.txt
const (
	proxySignature = "\r\n\r\n\x00\r\nQUIT\n"
	versionProxy   = 0x21
	familyTCP4     = 0x11
	familyTCP6     = 0x21
	publicationTLV = 0xE0
)

func proxyHeader(id string, remote, local net.Addr) ([]byte, error) {
	from, err := netip.ParseAddrPort(remote.String())
	if err != nil {
		return nil, err
	}
	to, err := netip.ParseAddrPort(local.String())
	if err != nil {
		return nil, err
	}
	source, target := from.Addr().Unmap(), to.Addr().Unmap()
	if source.Is4() != target.Is4() {
		return nil, errors.New("the two addresses are of different kinds")
	}
	family := byte(familyTCP6)
	if source.Is4() {
		family = familyTCP4
	}
	body := append(source.AsSlice(), target.AsSlice()...)
	body = binary.BigEndian.AppendUint16(body, from.Port())
	body = binary.BigEndian.AppendUint16(body, to.Port())
	body = append(body, publicationTLV)
	body = binary.BigEndian.AppendUint16(body, uint16(len(id)))
	body = append(body, id...)

	header := append([]byte(proxySignature), versionProxy, family)
	header = binary.BigEndian.AppendUint16(header, uint16(len(body)))
	return append(header, body...), nil
}
