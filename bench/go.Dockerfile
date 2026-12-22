# golang:1.25 with the standard library compiled, so that scoring does not compile it for every run.
FROM golang:1.25
ENV GOFLAGS=-buildvcs=false GOCACHE=/gocache
WORKDIR /warm
RUN go mod init warm && printf 'package warm\n\nimport "testing"\n\nfunc TestWarm(t *testing.T) {}\n' > warm_test.go \
    && go build std && go test ./... && go vet ./... && chmod -R a+rwX /gocache
