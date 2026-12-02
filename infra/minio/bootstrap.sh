#!/bin/sh
set -eu

bucket=$1
access_key=$2
secret_key=$3
if [ "$access_key" = "$MINIO_ROOT_USER" ] || [ "$secret_key" = "$MINIO_ROOT_PASSWORD" ]; then
    echo 'Use separate application and administrator credentials' >&2
    exit 2
fi
case "$bucket" in
    ""|*[!a-z0-9-]*) exit 2 ;;
esac

umask 077
config=$(mktemp -d)
trap 'rm -rf "$config"' EXIT
export MC_CONFIG_DIR="$config"
mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc mb --ignore-existing "local/$bucket"
if ! mc version info "local/$bucket" | grep -q 'is un-versioned'; then
    echo 'Expected a dedicated unversioned bucket' >&2
    exit 1
fi
mc anonymous set none "local/$bucket"
cat > "$config/policy.json" <<EOF
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": ["s3:PutObject", "s3:DeleteObject", "s3:GetObject"],
    "Resource": ["arn:aws:s3:::$bucket/workspaces/*"]
  }]
}
EOF
mc admin policy create local "finresearch-$bucket" "$config/policy.json"
mc admin user add local "$access_key" "$secret_key"
mc admin policy attach local "finresearch-$bucket" --user "$access_key"
