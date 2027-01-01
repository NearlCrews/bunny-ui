package tailnet

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"time"
)

// issuer signs certificates for the fictional names, in place of Let's Encrypt.
type issuer struct {
	template  *x509.Certificate
	key       *ecdsa.PrivateKey
	authority []byte
}

func newIssuer() (*issuer, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "Fictional authority"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(24 * time.Hour),
		IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign,
	}
	raw, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return nil, err
	}
	// The parsed one knows its own identifier, which each certificate must name.
	if template, err = x509.ParseCertificate(raw); err != nil {
		return nil, err
	}
	authority := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: raw})
	return &issuer{template, key, authority}, nil
}

// Certificate makes a certificate for the name, and returns it with its key.
func (t *Tailnet) Certificate(name string) ([]byte, error) {
	t.mu.Lock()
	refused := t.refusals["certificate"]
	t.mu.Unlock()
	if refused {
		return nil, errors.New("the authority is away")
	}
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, err
	}
	raw, err := x509.CreateCertificate(rand.Reader, &x509.Certificate{
		SerialNumber: big.NewInt(time.Now().UnixNano()), DNSNames: []string{name},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(23 * time.Hour),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}, t.issuer.template, &key.PublicKey, t.issuer.key)
	if err != nil {
		return nil, err
	}
	private, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return nil, err
	}
	var both bytes.Buffer
	pem.Encode(&both, &pem.Block{Type: "CERTIFICATE", Bytes: raw})
	pem.Encode(&both, &pem.Block{Type: "PRIVATE KEY", Bytes: private})
	return both.Bytes(), nil
}

// Authorities is what a browser of the fictional tailnet trusts.
func (t *Tailnet) Authorities() *x509.CertPool {
	pool := x509.NewCertPool()
	pool.AppendCertsFromPEM(t.issuer.authority)
	return pool
}
