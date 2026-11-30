# syntax=docker/dockerfile:1
# ---- build: vet, test and compile a static binary ----
FROM --platform=$BUILDPLATFORM golang:1.25-alpine AS build
ARG TARGETOS TARGETARCH
WORKDIR /src
COPY go.mod ./
COPY *.go ./
RUN go vet ./... && go test ./... \
 && CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -trimpath -ldflags="-s -w" -o /out/release-lab .

# ---- runtime: distroless, non-root, ~5 MB ----
FROM gcr.io/distroless/static-debian12:nonroot
ARG APP_VERSION=v1
ARG FAILURE_RATE=0
ARG EXTRA_LATENCY_MS=0
ENV APP_VERSION=${APP_VERSION} \
    FAILURE_RATE=${FAILURE_RATE} \
    EXTRA_LATENCY_MS=${EXTRA_LATENCY_MS}
LABEL org.opencontainers.image.source="https://github.com/Ehtasham-Arif01/k8s-release-strategies-lab" \
      org.opencontainers.image.title="release-lab" \
      org.opencontainers.image.version="${APP_VERSION}"
COPY --from=build /out/release-lab /release-lab
USER nonroot:nonroot
EXPOSE 8080
ENTRYPOINT ["/release-lab"]
