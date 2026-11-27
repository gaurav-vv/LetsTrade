<div align="center">

<img src="backend/api/static/logo.svg" width="88" alt="LetsTrade logo">

# LetsTrade

**A trading app for the Indian stock market that I built to learn trading without losing real money, and to find out, honestly, which "smart" trading ideas actually work.**

Live market data · paper trading with real charges · AI strategies tested on data they never saw · a built-in AI assistant · web + Android

</div>

<p align="center">
  <img src="docs/screenshots/home.png" width="23%" alt="Home">
  <img src="docs/screenshots/portfolio.png" width="23%" alt="Portfolio">
  <img src="docs/screenshots/pnl-calendar.png" width="23%" alt="Daily P&L calendar">
  <img src="docs/screenshots/octo-ai.png" width="23%" alt="Octo AI assistant">
</p>

---

## Why I built it

When I started learning to trade, every app, video and tip showed me the wins. Nobody showed the losses, and nobody could tell me whether a strategy *really* worked or just looked good on a chart.

So I built my own app with one rule: **nothing is trusted until it has been tested on months it has never seen, and every loss stays on screen.** It lets me practise with pretend money at real live prices, and it runs its own AI strategies every day in public, so I can watch which ideas hold up and which fall apart.

It runs around the clock on a cloud server, and I use it every day from my phone.

---

## What it does

**A market window**
Live prices for indices, stocks and options, Groww-style charts you can drag and zoom, the full option chain with open interest and PCR, news, and an IPO tracker that estimates listing profit from the grey-market premium.

**A practice account**
₹10 lakh of pretend money. Market, limit and stop orders, stop-loss and target, intraday square-off, F&O expiry: all with realistic Indian charges (brokerage, STT, exchange fees, GST, stamp duty). My own risk limits block an order before it can break them.

**AI strategies that trade in public**
Six automatic strategies trade on paper every market day and are settled with real prices. Their full record, losses included, is on screen. After a month live:

- The **price-range model** ("80% chance the price stays between A and B") held about **84% of the time** live, close to what it promises.
- The **up/down prediction** model was right only about **49% of the time**, no better than a coin flip, so the app labels it *practice only* instead of hiding the result.
- One overnight strategy made money; the direction-based ones lost, exactly as their tests predicted.

Getting an honest "this doesn't work" was one of the most useful things the project taught me.

**A daily P&L calendar**
Every trading day is a green or red tile; tap a day to see each trade that closed on it.

**Octo AI, a built-in assistant**
A chat (and voice) assistant that knows the app inside out and answers with *live* numbers from my account and the market: "why is my P&L negative today?", "explain this strangle". It can suggest a trade, but it never places one: I always confirm.

**Phone-first**
Designed for a phone screen first, with light and dark themes, and an Android app that wraps it.

<p align="center">
  <img src="docs/screenshots/fno.png" width="23%" alt="F&O">
  <img src="docs/screenshots/radar.png" width="23%" alt="Radar">
  <img src="docs/screenshots/stock.png" width="23%" alt="Stock page">
</p>

---

## How it's built

| Part | What I used |
|---|---|
| Backend | Python, FastAPI, pandas, scikit-learn |
| Frontend | Plain JavaScript, HTML and CSS, no framework, no build step |
| Mobile | Android (Java WebView), built and signed from the command line |
| Market data | Kotak Neo API (read-only), NSE public data |
| AI assistant | Google Gemini, with live app data sent alongside each question |
| Hosting | Linux cloud server, systemd, Caddy (HTTPS) |
| Testing | pytest: 214 automated tests |

Some of the problems I enjoyed solving:

- **Honest testing.** Models are trained on one period, tuned on a second and judged once on a third they never saw. After that they are frozen, so the live record stays a fair exam.
- **Speed on a free server.** The market-data API allows only a few calls per second. I added caching, request batching and a priority queue so a tap on the phone goes ahead of background jobs: switching option expiries went from up to 16 seconds to under half a second.
- **Getting P&L right.** I rewrote the profit-and-loss logic twice to match how real brokers report it: booked vs open, carried-over positions, trades that settle the next morning, and option expiry.
- **Running unattended.** Daily jobs download the day's data, settle trades, score the models against what really happened and load the exchange holiday calendar. The app has run every market day since launch.

---

## Safety and privacy

- **Paper money only.** The broker connection can only read data. Order methods are blocked in code, so no real order can ever be placed.
- My live app sits behind a PIN login with lock-out on wrong attempts, a strict content-security policy and protection against cross-site requests.
- No keys, passwords, trading data or trained models are in this repository.

---

## About this repository

This is a showcase of my work. Running it needs private API keys, months of market data and trained models, which aren't included. The code is shared so you can see how it's built; it is **not licensed for reuse**. All rights reserved.

---

<div align="center">

Built by **Gaurav** · [@gaurav-vv](https://github.com/gaurav-vv)

*Not investment advice. Everything in LetsTrade is pretend money for learning.*

</div>
