FROM docker.io/library/golang@sha256:187ee4553ae5186379f8d809ee20c9d2936de4d3054a5deedc189ec6128be5f2 AS build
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
