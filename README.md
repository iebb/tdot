# t.

An independent Telegram client for iPhone and iPad, with flexible chat organization, themes, translation and privacy controls.

The initial source snapshot is `db0722d6`, imported on 2026-10-11. The app follows the latest [Nagram](https://github.com/NextAlone/Nagram-iOS), currently `4ad90764`, with the Ayu enhancements and t.'s release configuration maintained on top. CI verifies the upstream revision before building and uploading. Upstream copyrights and license notices remain applicable.

- App name and icon: **t.**
- Bundle ID: `${BUNDLE_ID}`
- Telegram API identity: private `APP_ID` and `APP_HASH` values
- App Store Connect identity: private `ASC_APP_ID` value; primary language English (Canada)
- Branch: `master`

There is one client identity. Compatibility variants and other clients' API credentials are not used. All app identifiers and API credentials are loaded from the ignored local `.env` and matching GitHub Actions secrets, never from committed values.


Builds use your own private API registration.

## Developer settings

After signing in, tap the **Settings** tab ten times quickly and choose **Ayu** in **Debug Settings**. This opens the same tools for every signed-in user. They include Ghost Mode, local message history and archives, secret chat screenshot settings, and local Premium UI experiments. Local Premium does not grant a Telegram subscription. [Feature details](docs/upstream-sync.md)

## Build and distribution

GitHub Actions builds a signed arm64 App Store IPA with Share, Notification Content, Notification Service, Siri, Widget, and Broadcast Upload extensions, then uploads it to App Store Connect. See [CI setup](docs/tdot-ci.md) for signing requirements and [build notes](docs/build.md) for Bazel and Xcode details.

## App Store information

The primary listing is English (Canada). The [t. Privacy Policy](https://docs.kitta.co/tdot/) is hosted on Kitta Docs in the separate `tdot` section. Its source is maintained in [kitta-co/privacy-policy](https://github.com/kitta-co/privacy-policy). Support site source is in `AppStore/site`; deploy it to the configured Cloudflare Pages project.

## License and attribution

This project preserves upstream licenses and copyright notices in the source. Telegram is a trademark of Telegram Messenger Inc. t. is an independent client and is not endorsed by Telegram.
