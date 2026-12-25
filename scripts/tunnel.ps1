# Exposes the whole stack (Caddy on :8080) on a public https://*.trycloudflare.com URL.
# Uses the native cloudflared (Windows trust store, HTTP/2) which works behind TLS-inspecting proxies; on a plain
# network `docker compose --profile tunnel up -d tunnel` does the same from a container.
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
  Write-Error "cloudflared not found. Install: winget install Cloudflare.cloudflared (or download cloudflared-windows-amd64.exe)"
  exit 1
}
cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:8080
