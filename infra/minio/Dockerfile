FROM golang:1.25-alpine3.23@sha256:27b3069b25647beacd3745b0b2c83e2f9b8d3935455a32cd4531236ee1c960e0 AS build

ENV CGO_ENABLED=0 GOTOOLCHAIN=local
RUN go install github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z
RUN go install github.com/minio/mc@RELEASE.2025-08-13T08-35-41Z

FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2

COPY --from=build /go/bin/minio /go/bin/mc /usr/local/bin/
COPY bootstrap.sh /usr/local/bin/finresearch-minio-bootstrap
RUN adduser -D -u 10001 minio && mkdir /data && chown minio:minio /data \
    && chmod 755 /usr/local/bin/finresearch-minio-bootstrap

USER minio
ENTRYPOINT ["minio"]
CMD ["server", "/data", "--address", ":9000"]
