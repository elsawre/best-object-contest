# Best Object Contest

A small party game for a "bring an object" party. Every guest takes a photo of the object they brought, gives it a title and adds it anonymously. Everyone gets 100 coins to give to their favorite objects. At midnight the stage on the TV reveals the winners with a drumroll.

It runs on one laptop. Guests only need their phone: no app, no account.

![The stage on the TV: countdown during the party, the winner at the end](docs/stage.jpg)

![On the phones: join, vote, results](docs/phones.jpg)

## What you need

- A laptop with Python 3.8 or newer. On a Mac, `python3` is usually there already (if not, macOS offers to install it the first time you run it). On Windows, install it from [python.org](https://www.python.org/downloads/) and use `python` instead of `python3`.
- Nothing else: the whole app is the single file `contest.py`.

## Start

Download `contest.py` (or clone this repo), open a terminal in that folder and run:

```bash
python3 contest.py
```

The terminal then shows the links and the admin PIN, and the stage opens in your browser:

| Link | What it is for |
| --- | --- |
| Guests | The page guests open on their phones. The QR codes on the stage and on the sign lead there. |
| Stage | Put it on the TV or a projector: countdown, live numbers, QR code and, at the end, the winner reveal. |
| Admin | Voting end time, Wi-Fi details, closing the voting, removing objects or guests, all results. |
| Entrance sign | A printable A4 sign with QR codes for the Wi-Fi and the contest. |

Guests need to be on the same Wi-Fi as the laptop. Keep the laptop plugged in and awake; on a Mac, `caffeinate -di python3 contest.py` keeps it from going to sleep.

Options: `--port 8080` uses another port, `--kein-browser` does not open the stage automatically.

## Guests can't use your Wi-Fi? Online link

```bash
python3 contest.py --online
```

The app then also puts itself online with a free Cloudflare quick tunnel: no account, no sign-up. The guest link looks like `https://some-random-words.trycloudflare.com`, works on mobile data, and the QR codes switch to it by themselves.

This needs the small helper program `cloudflared`. If it is missing, the app prints a one-line command that downloads it into the right folder (on a Mac). Otherwise get it from the [cloudflared releases](https://github.com/cloudflare/cloudflared/releases) and put it next to `contest.py`, or install it with `brew install cloudflared`. On Windows, put `cloudflared.exe` somewhere on your PATH.

Good to know:

- The link changes every time you start the app.
- Quick tunnels come without an uptime guarantee. If the tunnel drops, the app makes a new link by itself and the QR code on the stage follows. Guests then scan again and log back in with their name and guest number.
- The stage on the laptop uses the local address, so it keeps running even while the tunnel is down.

## How the evening works

1. **Join.** At the entrance guests scan the QR code and enter their first name. They get a guest number and 100 coins.
2. **Add the object.** Take a photo, give it a title. Objects only show a number, the photo and the title; nobody sees who brought what.
3. **Vote.** Guests give their coins to the objects they like, 10 at a time, and can move them around until voting ends. You can't vote for your own object.
4. **Results.** Voting closes by itself at the set time (default: the next midnight) or earlier with "Close voting" on the stage. Then press "Show results" (or Space) on the stage: 3rd place, 2nd place, drumroll, winner. Only the winners' names are revealed, and everyone sees their own placement on their phone.

## Settings

Most things can be changed on the Admin page while the contest is running: when voting ends, how many winners the stage shows, the Wi-Fi name and password for the sign and the stage, and the guest link.

Coins per guest (100), coins per tap (10) and the name of the coins are at the top of `contest.py`. If you work in `src/`, change them in `src/server.py` and rebuild (see below).

## Data

Everything is saved in a folder `contest_data` next to `contest.py`: guests, votes and photos. A restart loses nothing. After the party, delete that folder, or use "Reset everything" on the Admin page.

## Changing the app

`contest.py` is built from the files in `src/`: a Python server that only uses the standard library, plus plain HTML, CSS and JavaScript. After changing something there, run

```bash
python3 build.py
```

and it writes a new `contest.py`. Some code comments and names are in German.
