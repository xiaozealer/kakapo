# Kakapo on iPhone

The companion app appears as **Kakapo** on iPhone.

A native iPhone app (`ios/`) that is a remote for the studio on your Mac. The books are made on the Mac, as they are
in the studio; the iPhone adds them, asks for chapters to be made, and plays them.

- **Books**: the books in the studio, with their covers and how much of each is made. **+** adds an ebook from Files
  (EPUB, PDF, DOCX, TXT and the rest the studio opens), and so does sharing one to Kakapo from Files, Safari or
  Mail. The studio finds its chapters, as when a book is opened on the Mac.
- **A book**: **Play** (or **Resume**, where you left it), **Generate** (the next chapter, the next 5 or 20 after the
  one you're on, or all that remain), what the studio is making, and the chapters that are read, each with the state the
  Mac shows: hollow while nothing is made, grey when some lines are, green when it is finished. A finished chapter
  plays; one that is not offers to be made.
- **Downloads**: **↓** on a book keeps its chapters on the iPhone: the ones made now, and the ones made later, the next
  time the app reaches the studio. They play with no connection, on the train or on a plane, and so do the book list,
  the covers and the chapter lists the app saw last. **Remove Downloads** frees the space.
- **The player**: back 15 s and forward 30 s, previous and next chapter, speed (0.75× to 2×), a sleep timer (minutes, or
  the end of the chapter), AirPlay and the chapter list. It keeps playing with the screen locked, with the Lock Screen,
  Control Center and AirPods controls. Where each book was left is kept on the phone.
- **Studio**: the studio's address, what it is making (Pause, Stop, Resume), and **Generate Ahead as You Listen**: when
  fewer than two chapters are ready after the one playing, the studio makes the next three. When a chapter ends and the
  next is still being made, the player waits for it.

It is in English and Simplified Chinese, as the studio is, and follows the phone's language and light or dark mode.

## What a chapter gets from the phone

A job asked for from the phone runs only the steps a chapter lacks, so that work done on the Mac stays as it is:

| The chapter | Steps |
|---|---|
| every line made, no MP3 yet | export |
| some lines made | generate the others, export |
| split, nothing made | cast, direct, generate, export |
| not split | split, cast, direct, generate, export |

A job started on the Mac runs every step it was given on every chapter: there, the cast step gives the book's voices to
lines the narrator reads, and the direct step directs lines never directed, and both make those lines again.

## Install

Needs a Mac with Xcode, and the iPhone paired with it (connected by cable the first time, **Trust** tapped) with
Developer Mode on (**Settings → Privacy & Security → Developer Mode**).

1. In Xcode, **Settings → Accounts**: sign in with your Apple Account (a free one will do).
2. Run:

   ```bash
   scripts/make_iphone.sh
   ```

   It builds the app, signs it with your team, installs it on the iPhone and opens it, set to this Mac's address on the
   local network (`http://<your Mac>.local:8770`) and with the studio's phone key (below). With a free Apple Account the
   app opens for 7 days; then run it again (the books, the downloads and where you left them are kept). A paid
   developer account makes it a year.
3. The first time, the iPhone refuses to open it until you trust your profile: **Settings → General → VPN & Device
   Management**, your Apple Development profile, **Trust**.

## Reach the studio from the iPhone

On its own the studio listens only on the Mac, because it has no sign-in and can read the workspace's audio.
`scripts/make_iphone.sh` makes a **phone key** (`studio/custom/phone_key`, once) and builds it into the app. When that
file is there, the studio also listens on the local network, and answers a device other than the Mac only when it brings
the key; the Mac's own studio page and Kakapo.app go on as before. Quit and reopen Kakapo on the Mac after the
key is made.

So, on the same Wi-Fi as the Mac, the app reaches the studio at `http://<your Mac>.local:8770` with nothing to type.
Download the books you want to take with you there; away from home, they play from the iPhone.

The key goes over the Wi-Fi in plain HTTP: it keeps out other people's devices that wander onto the studio, not someone
who can watch your home network. Delete `studio/custom/phone_key` and reopen Kakapo to make the studio the Mac's
only again; to change the key, delete it and run `scripts/make_iphone.sh` again.

### Away from home, live (optional)

To reach the studio itself from anywhere (to have chapters made while you're out), Tailscale does it without opening
it to anyone else:

1. Install [Tailscale](https://tailscale.com/download) on the Mac and on the iPhone, and sign in to both with the same
   account.
2. On the Mac: `tailscale serve --bg 8770`. It prints an address like `https://your-mac.your-tailnet.ts.net`, served
   only to your own devices.
3. In the app's **Studio** tab, give that address and tap **Connect**.

Keep the Mac awake and the studio open while books are made (**System Settings → Battery → Options → Prevent automatic
sleeping when the display is off**, on a Mac on power). `tailscale serve reset` stops serving it.

## Development

The project is `ios/Kakapo.xcodeproj` (iOS 26.1 and later, iPhone; SwiftUI). Its sources are a folder Xcode keeps
in step by itself, so a file added under `ios/Kakapo/` is built with no change to the project. The icon is the
Mac app's (`scripts/mac/Kakapo.icon`), copied to `ios/Kakapo/AppIcon.icon`; the accent is the studio's blue.
Strings are in `ios/Kakapo/Localizable.xcstrings`, the Chinese in the studio page's words.

In the simulator the studio is at `http://127.0.0.1:8770` (the Mac itself: no key needed). Builds take the studio's
address and key from the build settings `KAKAPO_ADDRESS` and `KAKAPO_KEY`; an address typed in the Studio tab
wins over the built-in one. Debug builds take launch arguments to show a screen without
tapping: `-debugOpen <book id>` opens a book, `-debugPlay <book id>` plays it muted and opens the player (with
`-debugMini YES`, only the mini player), `-debugTab studio` opens the Studio tab. Turn **Generate Ahead** off on a
simulator pointed at a real studio, or playing a book there starts jobs on it.

The app uses the studio's routes: `/api/info`, `/api/books` (the books and the job), `/api/books/{id}` (a book with each
chapter's state and `export_url`: its MP3; a studio without it gives the file name, and the app makes the URL), `/api/books/run`, `/api/books/job/pause`, `/api/books` (POST,
an ebook) and `/audio` (a chapter's MP3, with range requests for seeking), with the key in the `X-Kakapo-Key`
header or a `key` query parameter. Downloads are in the app's Application Support folder (`Downloads/<book id>/`, not
backed up to iCloud), and the last book list, books and covers seen in `Studio/`.
