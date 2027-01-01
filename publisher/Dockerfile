FROM docker.io/library/golang@sha256:9e90ede802d84ae4c908cea5ebd9751386bd5c925d94e51c45b38844341e4e50 AS build
ENV CGO_ENABLED=0 GOFLAGS=-mod=readonly GOTOOLCHAIN=local
WORKDIR /build
COPY go.mod go.sum ./
RUN go mod download tailscale.com
COPY *.go ./
RUN go build -trimpath -ldflags="-s -w" -o /publisher .

# The image holds one program and the public certificates, and no shell.
FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /publisher /publisher
USER 10001:10001
ENTRYPOINT ["/publisher"]
CMD ["serve"]
