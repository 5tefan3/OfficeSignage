# Office Signage

A small server that runs playlists of **images, videos, PowerPoint/PDF slides and
websites/dashboards** full screen on the office TVs, switching between items automatically
with a fade. Each screen shows its own playlist, and items can be scheduled (e.g. the lunch
menu at lunchtime). You manage everything from a web page on any PC on the LAN; changes
reach the screens within a second.

| Address | Who uses it |
|---|---|
| `http://<server>:8080/admin` | You: upload, reorder, show/hide, durations, settings (login required) |
| `http://<server>:8080/player` | The TV: full-screen player (no login) |

## Screenshots

The player on the TV, showing one item of its playlist full screen:

![Player](docs/screenshots/player.png)

The admin page: screens and their playlists, adding content, and the content list with
images, a video, a PDF deck, websites (live and as a screenshot) and a scheduled lunch menu:

![Admin page](docs/screenshots/admin.png)

## Install on the server (Windows Server 2025)

1. Copy this folder to the server and install the prerequisites in an **elevated**
   PowerShell:

   ```powershell
   .\Install-Prerequisites.ps1
   ```

   It installs the latest **Python 3** and **LibreOffice** (for PowerPoint uploads) for all
   users, straight from python.org and documentfoundation.org, after checking that the
   installers are signed by their publishers. It skips anything already up to date, so you
   can run it again later to update. `-WhatIf` shows what it would do; `-SkipLibreOffice`
   leaves LibreOffice out (PDF slides still work). The server needs internet access for this.

   To install by hand instead: Python 3.11 or later from python.org with *Install Python for
   all users* ticked (the service account can't use a per-user install), and LibreOffice.
2. Open a **new** elevated PowerShell (so it sees the new Python) and run:

   ```powershell
   .\Install-OfficeSignage.ps1
   ```

   It installs to `C:\Program Files\OfficeSignage`, opens TCP 8080 on Domain/Private
   networks, registers the scheduled task **OfficeSignage** (starts at boot as LOCAL SERVICE,
   restarts if it stops), and prints the admin password.

To update, copy the new version over and run the script again: content, settings and the
password are kept. To remove the task and firewall rule: `.\Install-OfficeSignage.ps1 -Uninstall`.

Files on the server:

- `data\config.json` – port, admin user and password (edit, then restart the task)
- `data\media\` – uploaded files
- `data\shots\` – latest website screenshots
- `data\logins\` – saved sign-in cookies (sensitive)
- `data\signage.db` – playlist and settings
- `data\logs\signage.log` – log

Back up the `data` folder to keep everything.

## Running on a machine with Hyper-V

If the machine running the server also has Hyper-V with an **external virtual switch**,
the server's own network traffic passes through that switch. With **Software RSC**
switched on (the default since Windows Server 2019 / Windows 10), downloads *from* the
machine to other devices can drop to about 1 Mbit/s, while internet and everything else
seem fine. On the screens, images and screenshots still show, but **videos freeze on
the first frame** because their data arrives too slowly.

**Check:** open `http://<server>:<port>/videotest` on the screen and press OK. The
*Download speed* line at the top should show tens of Mbit/s or more. About 1 Mbit/s
means this problem.

**Fix, best option first:**

1. **Turn off Software RSC on the external switch.** It takes effect immediately and
   stays after a restart (elevated PowerShell on the server):

   ```powershell
   Get-VMSwitch -SwitchType External | Set-VMSwitch -EnableSoftwareRsc $false
   ```

   This costs slightly more CPU on very fast connections and is otherwise harmless.
   To undo: the same command with `$true`. Check the state with
   `Get-VMSwitch | Format-Table Name, SwitchType, SoftwareRscEnabled`.

2. **On a laptop, don't bridge Wi-Fi into Hyper-V.** An external switch on a Wi-Fi
   adapter (shown as a *Network Bridge* in `Get-NetAdapter`) is slow and unreliable in
   general. Remove that switch and give the VMs the built-in **Default Switch**
   instead: they still get internet through NAT, and the laptop's own traffic goes
   straight over Wi-Fi.

3. **Still slow on a server with a cable?** Some network adapters (often Broadcom) also
   need VMQ turned off on the physical adapter:

   ```powershell
   Disable-NetAdapterVmq -Name "<physical adapter name>"
   ```

   If needed, also turn off packet merging on the virtual and physical adapters:
   `Disable-NetAdapterRsc -Name "vEthernet (<switch>)", "<physical adapter name>"`.

4. **Running the signage server in its own VM** also works: give the VM an external
   switch with Software RSC turned off as in option 1.

After any change, run `/videotest` on the screen again to confirm the speed.

## Set up the TV (Samsung Q70D)

1. Give the server a fixed IP (or DHCP reservation) and use the **IP address** on the TV;
   the TV may not resolve Windows server names.
2. Open the **Internet** app on the TV, go to `http://<server-ip>:8080/player`
   and bookmark it. Press OK once to go full screen.
3. Give each screen a name in its address, e.g.
   `http://<server-ip>:8080/player?name=Reception`. The name is how the admin page knows
   the screen and which playlist it shows (see *Screens and playlists*).
4. Turn off things that interrupt it: *Settings → General → Power and Energy Saving*:
   **Auto Power Off → Off**, **Screen saver → Off**, and turn off **Energy saving** /
   **Auto standby** if present.

The TV's own browser does not start by itself after the TV has been turned off. For an
unattended screen, plug in a small streaming stick (e.g. Fire TV Stick or Chromecast with
Google TV running *Fully Kiosk Browser*) or a Raspberry Pi in kiosk mode, pointing it at the
player address. The player also reloads itself every 6 hours (setting) to keep the TV
browser healthy; it only reloads when the server is answering.

## Screens and playlists

- **Playlists** (e.g. *Main*, *Lunchroom*, *Reception*) are managed under **Screens &
  playlists**. *Main* always exists and can't be deleted; click a playlist's name to rename it.
- **Screens** appear automatically the first time they open the player. Choose the
  playlist in the screen's dropdown; it switches within a second, without a reload.
  **Switch all screens to …** changes every screen at once. Unnamed screens are listed
  by IP address; offline screens can be removed with **Forget**.
- **Items** have **Show on** checkboxes, so one item (e.g. the lunch menu) can be on
  several playlists without uploading it twice.
- **Content → Show items on** filters the list to one playlist. While a playlist is
  selected there, new uploads and websites go on it; with *All playlists* they go on *Main*.
- The order of items is shared: each playlist plays its items in the list order.

## Scheduling

Each item has a **Schedule** (click *Edit*):

- **Days:** tick the weekdays; none ticked means every day.
- **From / to:** a time of day. Windows can cross midnight (22:00 to 06:00).
- **Dates:** an optional first and last day, e.g. for a campaign or an event.
- **Only show this while it is active:** while the item's window is on, the screens on
  its playlists show only it (and any other active "only this" items); the rest of the
  playlist pauses and continues afterwards.

Example, lunch menu: upload the menu, set *Mon–Fri, 11:00 to 13:30*, tick *Only show
this while it is active*. The screens switch to the menu at 11:00 and back at 13:30.

![Schedule editor for a lunch menu](docs/screenshots/schedule.png)

The server's clock decides, so all screens agree even if a TV's clock is wrong. Screens
pick up a start or stop within about 20 seconds. Items outside their window show
**Not showing now** in the admin page.

## PowerPoint and PDF

- Upload **.pptx / .ppt / .ppsx / .odp** or **.pdf**. The server turns it into one image per
  slide (*Converting…* while it works); the slides play in order. **Seconds per slide**
  sets the time per slide (default: the image duration).
- **PowerPoint needs LibreOffice on the server** (free, libreoffice.org, or
  `winget install TheDocumentFoundation.LibreOffice`). The installer warns if it's missing,
  and so does the upload box. To use another location, add `"soffice_path"` to
  `data\config.json`.
- **PDF needs nothing extra** and keeps the exact fonts and layout: in PowerPoint use
  *File → Export → Create PDF*. Recommended when the slides use fonts the server doesn't have.
- Animations, transitions and embedded videos are not kept; each slide is a still picture.
- To update a presentation, upload the new version and delete the old item.

## Presenter mode

For giving a presentation on a TV: the slides stay up until you press a button, instead
of changing on a timer.

1. Put the presentation on a playlist of its own (e.g. *Board meeting*) and switch the
   screen to it under *Screens & playlists*.
2. Tick **Presenter mode** on that screen. The screen stops on the slide it is showing and
   shows *3 / 12* in the corner for a moment after each change.
3. Step through the slides with the TV remote:
   - **OK** (pointer mode on the Samsung browser): click on the right two thirds of the
     screen for the next slide, on the left third for the previous one.
   - **Arrow keys, Channel up/down, fast forward/rewind** where the TV's browser passes
     them to the page (the Samsung browser uses the arrows to move its pointer).
   - A **presentation clicker** or keyboard on a PC or stick player (Page Down/Up, arrows,
     space).
   - Or the **◀ Previous / Next ▶** buttons next to the screen in the admin page, from a
     laptop or phone.
4. Untick **Presenter mode** afterwards; the screen plays by itself again.

The first button press after the player opens only switches it to full screen. Videos
play to the end and stay on their last frame; websites stay until you step on. A screen
can also always start in presenter mode with `present=1` in its address:
`/player?name=Board%20room&present=1`. Presenter mode skips the automatic page reload.

## Content tips

- **Video:** any MP4/WebM/M4V works. On upload the server converts it to H.264 MP4, at most
  1920 px wide, with its sound as AAC (*Converting…* in the playlist; it reaches the screens
  when done). Phone and camera videos are often HEVC/H.265 or 10-bit, which browsers show as
  a still frame; the conversion fixes that. Videos uploaded before this existed have a
  **Convert** button. Videos play until the end, unless you set a duration.
- **Sound:** videos play with sound. Untick **Sound** on a video to play it silently; files
  without a sound track show *No sound*. To keep one screen silent whatever the videos
  say (a meeting room, say), add `mute=1` to its address:
  `/player?name=Meeting%20room&mute=1`. Browsers allow sound only after someone has pressed
  a button on the page, so after the player opens or reloads, a video may first play
  silently with *Press OK or click to turn on sound*: press OK on the TV remote once, and
  sound stays on until the page reloads. Videos uploaded before sound support was added
  were stored without sound: upload them again to get it.
- **When something doesn't play,** the screen reports why under *Screens* in the admin
  page (e.g. unsupported format, autoplay blocked by the browser).
- **Browser on the Windows Server itself:** Windows Server has no Media Foundation by
  default, so Edge there reports every MP4 as "cannot play this video format". Only needed
  if you open the player on the server: `Install-WindowsFeature Server-Media-Foundation`
  (requires a restart).
- `test-media\Moving test pattern.mp4` is a 15-second clip that moves every frame; use it
  to check that a screen really plays video.
- **Troubleshooting a screen:** open `http://<server>:<port>/player?debug=1` on it. A
  green overlay shows the browser version, whether it supports H.264, and what the
  current video is doing (time, paused/playing, errors, recent events).
- **Video test page:** open `http://<server>:<port>/videotest` on a screen and press OK.
  It plays six short variants (with/without sound track, muted or not, different
  profiles and start methods), shows which ones really play, and writes the results to
  the server log (`Video test from …`).
- **TV mode** (off by default, turn on with `?tvmode=1`): for screens whose browser
  can't play video inside fading elements. Videos then play in a single always-visible
  player without crossfade, and if a video shows no frames the player switches to
  Media Source Extensions (MSE) or a full download and remembers what works for that
  screen. Force a method with `?video=src|mse|blob`. The Samsung Q70D doesn't need it.
- **Video frozen on the first frame?** Run `/videotest` on the screen first: if the
  download speed is low (a few Mbit/s), it's the network, not the video. See
  [Running on a machine with Hyper-V](#running-on-a-machine-with-hyper-v).
- **Images:** 1920×1080 (16:9) fits the screen exactly. The *Fill screen* setting crops
  other sizes instead of adding black bars.
- **Websites, live page:** the TV shows the real page in a frame. Many public sites
  (Google, Microsoft 365, news sites) refuse this and come up blank. Monitoring tools
  usually allow it: Grafana `allow_embedding = true`; PRTG, Zabbix and Uptime Kuma have
  public/kiosk dashboard URLs.
- **Websites, screenshot:** for pages that come up blank, set *Show as → Screenshot*.
  The server opens the page in a headless Chromium (1920×1080) every *Update every*
  seconds (default 300, minimum 30) and the TV shows the latest picture. Before the
  picture is taken it waits until the page's loading placeholders (grey shimmer bars,
  spinners) are gone, up to 45 s; if a page is still loading after that, the previous
  picture is kept. *Wait* adds extra time after that for chart animations (default 2 s).
- **Cookie banners and pop-ups:** click **Set up page** on a screenshot item. The page
  opens in the server's browser; click *Accept*, close pop-ups, and click **Save**. The
  choices are kept (as a saved sign-in called *Page: …*) and used for every screenshot.
  For *live page* items this isn't possible: the TV shows the site itself, so switch
  pages with banners to screenshot mode. The admin page shows when the
  last screenshot was taken, or why it failed. Cookie banners will be in the picture.
- **Pages that need a login** (e.g. Secure Score on admin.microsoft.com): see below.

## Saved sign-ins (screenshots of login-protected pages)

1. In **Saved sign-ins**, add a name and the start page (e.g. `https://admin.microsoft.com`).
   A window opens showing the server's own browser.
2. Click in the picture and type to sign in, just like a normal browser (MFA, number
   matching and Authenticator approval all work). For passwords you can paste with Ctrl+V,
   or use the text box at the bottom. Answer **Yes** to "Stay signed in?".
3. When you see the page you want, click **Save sign-in**.
4. On the website item, set *Show as → Screenshot* and choose the sign-in.
   For Secure Score use `https://security.microsoft.com/securescore`.

Each screenshot saves the cookies the site refreshes, so the sign-in lasts as long as the
site allows (Microsoft: usually up to 90 days, or what your Conditional Access sign-in
frequency says). When it expires, the TV keeps showing the last good picture and the item
says *Signed out – sign in again*; click **Sign in again**.

**Security, please read:**

- Use a **dedicated account with read-only rights** (e.g. *Security Reader* or
  *Global Reader*), never a Global Admin. The saved cookies give the same access as the
  account, without the password or MFA.
- The cookies are stored in `data\logins\` on the server, which only administrators and
  the service can read. Back up and protect the `data` folder accordingly.
- The admin page runs over plain HTTP. What you type in the sign-in window travels over
  the LAN unencrypted, so do the sign-in from the server itself
  (`http://localhost:<port>/admin` via RDP) or from a trusted network.
- Conditional Access policies that require a compliant or hybrid-joined device will block
  the server's browser; exclude this account or allow it from the office network.
- **Play now** jumps the screens to an item immediately; the playlist continues from there.

## Run locally for development

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install --only-shell chromium
.\.venv\Scripts\python -m signage
```

Then open http://localhost:8080/admin. The password is generated into `data\config.json`.

## Roadmap

- HTTPS for the admin page
- Secure Score as a native tile via Microsoft Graph (no browser session needed)
- Replace a presentation in place (keep its playlists and schedule)
