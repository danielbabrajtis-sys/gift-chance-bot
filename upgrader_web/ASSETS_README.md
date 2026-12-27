# SUKUNA UP assets

Static URL prefix: `/upgrader/assets/` maps directly to the `upgrader_web/` folder.

Required files:
- `upgrader_web/sukuna-banner.png` — header/game/profile banner.
- `upgrader_web/sukuna-cat.png` — header avatar and Sukuna cat artwork.
- `upgrader_web/gifts/finger.webp`
- `upgrader_web/gifts/domain.webp`
- `upgrader_web/gifts/seal.webp`
- `upgrader_web/gifts/blade.webp`
- `upgrader_web/gifts/vessel.webp`
- `upgrader_web/gifts/eye.webp`
- `upgrader_web/gifts/shrine.webp`
- `upgrader_web/gifts/blood.webp`

Gift paths are configured in `upgrader_web/gifts.json`. You can use PNG instead of WebP by changing the matching `localPath` there.

TGS files can be stored in `upgrader_web/gifts/tgs/`, but browsers do not display Telegram's compressed TGS format in an ordinary img tag. Convert TGS to animated WebP, or provide Lottie JSON plus a Lottie player before using it in the UI.

If a banner or cat PNG is missing, its image element hides itself. If a gift image is missing, the UI tries `sukuna-cat.png` and hides the image if that fallback is also unavailable.
