#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")/.."
dir="$PWD/.signing"
name='LyricPhase Local Signing'
service=com.local.grainplayer.signing-p12
login=$(security default-keychain -d user | sed 's/^ *"//; s/"$//')
mkdir -p "$dir"
if [ -L "$dir" ]; then echo "签名目录不能是符号链接。" >&2; exit 1; fi
chmod 700 "$dir"
if [ -d "$dir/identity" ]; then
    if [ -s "$dir/identity/local.p12" ] && [ -s "$dir/identity/account" ] && [ -s "$dir/identity/fingerprint" ]; then
        echo "项目签名身份已就绪。"; exit 0
    fi
    echo "签名目录不完整，请检查 .signing/identity/ 中的现有文件。" >&2; exit 1
fi
mkdir "$dir/.setup-lock" || { echo "另一次签名初始化尚未完成。" >&2; exit 1; }
temp=$(mktemp -d "$dir/.setup-lock/setup.XXXXXX")
trap 'rm -rf "$temp"; rmdir "$dir/.setup-lock"' EXIT
mkdir "$temp/identity"
password=$(/usr/bin/openssl rand -hex 32)
if security find-certificate -c "$name" -p "$login" > "$temp/cert.pem"; then
    subject=$(/usr/bin/openssl x509 -in "$temp/cert.pem" -noout -subject -nameopt RFC2253)
    if [ "${subject#subject=}" != "CN=$name" ] && [ "${subject#subject= }" != "CN=$name" ]; then
        echo "找到的证书名称不匹配，请检查登录钥匙串。" >&2; exit 1
    fi
    /usr/bin/openssl x509 -in "$temp/cert.pem" -outform der -out "$temp/cert.der"
    xcrun clang -fobjc-arc -Wno-deprecated-declarations -framework Foundation -framework Security \
        Mac/copy-signing-identity.m -o "$temp/copy-identity"
    printf '%s' "$password" | "$temp/copy-identity" "$login" "$temp/cert.der" "$temp/identity/local.p12"
else
    lookup_status=$?
    if [ "$lookup_status" != 44 ]; then echo "无法读取登录钥匙串。" >&2; exit 1; fi
    if codesign -dr- build/LyricPhase.app 2>&1 | grep -q 'certificate leaf = H'; then
        echo "现有构建使用固定证书，请先将原签名身份导入登录钥匙串。" >&2; exit 1
    fi
    cat > "$temp/openssl.cnf" <<'CONFIG'
[req]
prompt = no
distinguished_name = subject
x509_extensions = signing
[subject]
CN = LyricPhase Local Signing
[signing]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
CONFIG
    /usr/bin/openssl req -new -x509 -newkey rsa:3072 -sha256 -days 3650 -nodes \
        -config "$temp/openssl.cnf" -keyout "$temp/key.pem" -out "$temp/cert.pem"
    printf '%s\n' "$password" | /usr/bin/openssl pkcs12 -export -name "$name" -inkey "$temp/key.pem" \
        -in "$temp/cert.pem" -out "$temp/identity/local.p12" -passout stdin \
        -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1
fi
/usr/bin/openssl x509 -in "$temp/cert.pem" -outform der | shasum | awk '{print $1}' > "$temp/identity/fingerprint"
account=$(uuidgen)
security add-generic-password -s "$service" -a "$account" -w "$password" -T /usr/bin/security "$login"
printf '%s\n' "$account" > "$temp/identity/account"
mv "$temp/identity" "$dir/identity"
echo "已配置 LyricPhase 项目签名身份。"
