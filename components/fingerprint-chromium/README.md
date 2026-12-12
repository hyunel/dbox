# fingerprint-chromium Component

Optional browser component powered by [`adryfish/fingerprint-chromium`](https://github.com/adryfish/fingerprint-chromium). Once installed, URLs opened via `xdg-open` / `$BROWSER` or the `browser` command automatically launch inside the active `dbox` environment with its proxy, timezone, locale, and isolated `$HOME`.

## Install & Remove

```bash
# Download latest Linux release from GitHub & build runtime layer
dbox component install fingerprint-chromium

# Or reuse an existing local binary directory (skip download)
DBOX_CHROMIUM_SRC=/path/to/chromium dbox component install fingerprint-chromium

# Remove
dbox component rm fingerprint-chromium
```

## Usage

```bash
# Launch directly inside an environment
dbox run jp --no-cwd -- browser

# Or bind `browser` across multiple environments for interactive selection
dbox bind browser jp
dbox bind browser de
browser https://ipinfo.io
```

> [!TIP]
> Recommend setting `--shm-size 1g` on environments that run the browser (`dbox set jp --shm-size 1g`).

## Fingerprint Configuration

All browser fingerprint options are configured per environment via `dbox create/set --env KEY=VAL` (no changes to `dbox` core needed):

| Env Variable | Default | Description |
| :--- | :--- | :--- |
| `FINGERPRINT` | Auto (from `/etc/machine-id`) | 32-bit integer fingerprint seed |
| `FINGERPRINT_PLATFORM` | *(unset)* | Spoofed OS platform: `windows`, `linux`, `macos` |
| `LANG_CODE` | Derived from env `LANG` | Browser UI language (e.g. `ja-JP`, `en-US`) |
| `ACCEPT_LANG` | Derived from `LANG_CODE` | `Accept-Language` header (e.g. `ja-JP,ja,en-US,en`) |
| `WM_CLASS` | *(unset)* | Window class name for desktop taskbar grouping |

### Example

```bash
dbox set jp \
  --shm-size 1g \
  --env FINGERPRINT=1084884077 \
  --env FINGERPRINT_PLATFORM=windows \
  --env LANG_CODE=ja-JP \
  --env ACCEPT_LANG=ja-JP,ja,en-US,en \
  --env WM_CLASS=FingerprintChromiumJP
```

Profile data (cookies, sessions, cache) is persisted inside each environment's isolated home at:
`~/.dbox/envs/<env>/home/.config/fingerprint-chromium`
