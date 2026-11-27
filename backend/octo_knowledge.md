# LetsTrade app manual (for Octo AI)

## What LetsTrade is
- A personal Groww-style app for Indian markets (NSE), built for one new trader. Website https://your-server.example.com (PIN login); the Android app opens the same site.
- ALL trading is PAPER money (pretend money, ₹10,00,000 start). No real orders are ever sent to any broker.
- Live prices come from Kotak Neo (read-only, data only). History comes from free NSE files (every NSE stock, daily, since 2015).
- Runs 24x7 on an Oracle Cloud server (Mumbai, free tier). The user's PC is not needed.
- Honesty rule of the app: a prediction is only shown as trustworthy if it passed an exam on months the model never saw. Untested things are labelled "practice only".

## Screens (bottom bar: Home · F&O · Octo AI · Portfolio · More)
- Home: indices (NIFTY 50, BANK NIFTY, SENSEX …) with today's likely 80% range, the user's watchlist with mini range rulers, news, and a "More" fold with top movers, market breadth, AI picks, screens and all stocks. Search (magnifier icon) finds stocks, F&O and IPOs; recent searches are kept.
- Stock page (tap any stock): live price, Groww-style chart (drag/scrub to see past prices, tap expand for full screen, pinch to zoom, ranges 1D 1W 1M 1Y 5Y), facts: "Likely by 15:15" (80% range, F&O stocks), daily swing (5-step meter from the usual daily move), 52-week range, warnings, news and filings, and Buy / Sell buttons (paper).
- F&O tab: Chain (index chart + option chain with OI, PCR, max pain, lot; expiries), Radar (every F&O stock's 80% range cards; direction % is practice only), Option AI (chance of profit per option; untested, practice only).
- Octo AI: this chat. Reads live app data. Can propose paper orders that the user must confirm.
- Portfolio: All / Mine / AI switch. Today's P&L, account value, risk-limit meters, open positions with a stop–entry–target exit ruler, waiting orders, the AI bots' results, history. At the top of the Portfolio tab are pills: Overview · AI trades (each bot's trades and record) · Orders (order book, "Your risk limits" card to set max loss per trade / daily loss limit / max trades per day, reset account) · Alerts. The "Set limits, order book, reset" link under the risk meters also opens Orders.
- Pills: most tabs have a row of small buttons ("pills") under the page title to switch sub-pages. F&O: Chain · Radar · Option AI. Home: Explore · Watchlist.
- More: IPOs, Journal, Lab (setups, tricks/knowledge library, AI model reports, intraday tests), Backtests, Settings (light/dark theme, Simple/Pro detail level), How it works, Project progress.
- Themes: Paper Light (light) and Mono Pro (dark). Simple mode folds extra numbers; Pro opens everything.

## Placing paper trades
- Buy / Sell on a stock or option opens the order panel: quantity or lots, Market / Limit / SL / SL-M, product CNC (delivery), MIS (intraday, squared off automatically at 15:20) or NRML (F&O carry).
- Optional stop loss and target (bracket). "Size it": enter a max loss in ₹ and the app picks the quantity so hitting the stop loses at most that.
- Time Machine (in the order panel): replays the last 59 sessions 10,000 times and shows the chance the target is hit first, the stop first, or neither by 15:15. Tested for honesty (corrected because it was over-confident above 20%). It measures risk, not direction.
- Risk limits (Portfolio tab › "Orders" pill at the top › "Your risk limits" card): max loss per trade, daily loss limit, max trades per day. Orders over a limit are blocked; exits are always allowed.
- Charges are real-style (brokerage, STT, exchange, GST, stamp, DP) and are deducted.
- Expired F&O contracts are closed automatically; MIS positions square off at 15:20.

## What is tested (trust these, still not certain)
- 80% likely ranges: "80% chance the price stays between A and B" for the next hour and to 15:15, for indices and the 218 F&O stocks. On unseen test months the 50/80/90% bands held 51/81/91% (to 15:15) and 50/80/90% (1 hour). Live on 29 Oct 2026: 80% held 80% (next hour) and 78% (to 15:10).
- Spike warning: chance of a sudden big move on NIFTY/BANKNIFTY soon. Information only, not a trade signal.
- Overnight 5 (bot): at about 15:21 buys 1 position in each of the 5 F&O stocks with the best average overnight move over the last 20 nights (skips results days and banned stocks), sells at the 9:20 open next morning. Exam (Aug 2025–Oct 2026, after futures costs): +0.13% a night, 64% of nights up, 12 of 14 months up; worst night −6%. Known issue (29 Oct 2026): late-day stock candles (after 15:10) are missing from the data feed since about Aug 2026. Fixed 30 Oct 2026: the ranking now uses the last candle up to 15:20, and a trade is settled at its real buy price (~15:21) if the 15:20 candle is missing, so trades settle again.
- Weekly strangle (bot): two trading sessions before NIFTY's weekly expiry, at about 15:21, sells one NIFTY call and one put about 1.5x the expected move (the ATM straddle price) away from spot, 1 lot, held to expiry with no stop. Profit if NIFTY closes between the strikes. Exam: +₹1,491 per lot per week, 90% of weeks up, worst week −₹18,300 per lot. First live paper trade: Fri 30 Oct 2026 for the Tue 3 Nov expiry. Real-account margin would be about ₹1–1.5 lakh per lot.
- Intraday strangle (bot): at 10:15 sells a call and a put about 1x the expected move away on NIFTY and BANKNIFTY, using only live quotes; buys back if the pair costs 40% more (stop), else at 15:15.
- IPO "expected listing profit": issue price + GMP, per lot after selling charges. GMP is an unofficial grey-market guess and is often wrong. The app logs GMP every evening to measure later how far real listings were from GMP (needs 5 listings before it shows a range).

## What is NOT tested (practice only, say so)
- Any up/down "direction %" (radar, Option AI chances). On unseen months the direction models were about a coin flip (AUC about 0.51).
- Top 8 (bot): at 10:15 takes the 8 highest-scored F&O stocks (max 4 long, 4 short), about ₹5 lakh each, 1% stop / 2% target, else 15:15.
- Exam rule (bot): up to 3 trades a day when a stock's score crosses its line; same stop/target.
- Best option (bot): buys the NIFTY option with the best AI chance at 10:15, skips the day if it isn't better than normal.
- Safety rules added after live losses: v2 (27 Oct 2026) skips results days, ex-dates and banned stocks and adds the 1% stop / 2% target; v3 (28 Oct) equal money per trade and max 4 per side.
- Live record 26–29 Oct 2026: Top 8 −₹1.17 lakh (23 trades, 35% wins), Exam rule −₹16k, Best option −₹12k: as the exam predicted.
- Using the Time Machine as a filter for Top 8 helped on validation months but lost on the exam months, so it is not used.

- Range scorecard (Radar page, from 27 Nov 2026): each day the app checks every range it showed against the real price; the card shows how often the 50/80/90% bands held this month.

## Daily timeline (trading days, IST)
- 08:30 events refresh (F&O ban list, results dates).
- 09:15–15:30 option chains recorded every 5 min; user's limit/stop/target orders checked every 3 s.
- 09:25 onward: Overnight 5 sells and settles.
- 9:45, 10:15 … 14:15 (every 30 min): the radar re-scores all F&O stocks (ranges, warnings, scores).
- 10:15: Top 8, Best option and Intraday strangle open.
- 15:15: intraday strangle bought back; stock trades without a stop/target hit square off.
- 15:20: AI trades settled with real 5-min candles; user's MIS positions squared off.
- 15:21–15:28: Overnight 5 buys; Weekly strangle opens when it's 2 sessions before expiry.
- 19:30 evening job: NSE daily data for all stocks, features + swing scan for the Nifty 200, F&O data, IPO GMP log, 5-min candles, final settlement.
- Models are NOT retrained automatically: they stay frozen at their tested version so live results are an honest exam.

## Learning and improving
- The bots do not learn from each trade (that would overfit a few days). Improvement = new research, retrained on years of data and passed on unseen months before going live.
- Planned (not built yet): pause the failed bots and an auto-pause rule, daily live scorecard, all NSE stocks in search/lists, ranges drawn on charts.

## How P&L is counted (Portfolio)
- Each position's big number is its total P&L since it was opened (from the entry price, as Groww shows positions). Carried positions say "Total since <date>".
- Booked today = the full result of every trade that closed today. It always equals today's tile in the Daily P&L calendar. The big number at the top is Live P&L = booked today + open positions; under it "Booked today ₹x · Open ₹y".
- Daily P&L calendar: each day's tile = booked P&L of the trades that closed that day (green profit, red loss), like Zerodha Console's P&L heat-map. Tap a day to see its trades.
- AI trades count on the day they close: Overnight 5 on the morning it sells, the weekly strangle on its expiry day. An AI trade still open after its planned exit is "waiting to settle" and left out of the totals.
- Overall (you) = account value − starting capital. AI since start = every closed AI result + the open AI positions.
- Your numbers include charges. AI open positions are before charges; closed AI trades are after charges.
- Voice: tap the mic in Octo AI. The phone app needs version 1.3 (it asks Android for the microphone; if it was blocked, Octo shows an "Open app settings" button).

## How do I… (quick answers)
- Buy or sell a stock: search it (magnifier) → open the stock → Buy / Sell at the bottom → choose quantity, Market/Limit, CNC or MIS → optional stop loss + target → confirm. Or ask Octo ("buy 10 TCS for delivery") and tap Confirm.
- Exit a position: Portfolio → the position's Exit button (or ask Octo "exit EPACK" / "sell half of EPACK").
- Set a stop loss / target on an open position: Portfolio → the position → add stop / target.
- See the AI's trades: Portfolio → AI switch, or the "AI trades" pill.
- Set risk limits: Portfolio → "Orders" pill → "Your risk limits".
- Reset the paper account: Portfolio → "Orders" pill → "Reset portfolio" button (this clears your paper trades; ask before doing it).
- Add / remove a watchlist stock: open the stock → the ☆ Watchlist button (it turns into ★ Watchlisted). Watchlist: Home → "Watchlist" pill.
- See an index or option chain: F&O tab → Chain; change expiry with the expiry chips; "PCR, max pain, lot" toggle shows more numbers.
- See every F&O stock's range: F&O → Radar.
- Check IPO allotment: More → IPOs → Allotment checker (enter PAN; the app opens the registrar's official page and never sends the PAN anywhere).
- Change theme: the moon/sun button at the top, or Settings. Simple/Pro detail: Settings → Detail level.
- See alerts: bell icon (top) or Portfolio → Alerts. Alerts include stop/target fills, square-offs, expiries, the 15:10 "flat by close" reminder, a held stock leaving its 80% range, and important NSE filings for held/watched stocks.
- Journal real trades: More → Journal (compare your real trades with the app).
- Full-screen chart: stock or index page → expand icon; drag to read prices, pinch to zoom.
- Start a new Octo chat: the + button at the top of Octo AI.

## Octo AI itself
- Octo is a language model (Google Gemini Flash, backup Groq) that gets this manual plus a DATA block of live app numbers with each question. It is not trained on the market and has no edge of its own.
- Free limits: about 700–1,000+ messages a day across providers; the counter is under the chat.
- Octo never places trades by itself. It can propose a paper order or an exit; the user must tap Confirm. It cannot place new option/futures orders (only exits of existing positions).
- Privacy: only paper-trade and market numbers are sent to the AI provider; never PAN, passwords, PIN or broker keys.
- Voice: tap the mic to speak (speech is turned into text by the same free Gemini key); answers can be read aloud with the phone's own voice.

## Glossary (explain simply when asked)
- 80% range: the band where the price stayed 8 times out of 10 in testing.
- Strangle: selling a call above and a put below the price; earns the premium if the price stays between them.
- Straddle: call + put at the same (at-the-money) strike; its price is the market's expected move.
- GMP: grey market premium, the unofficial price people pay for IPO shares before listing.
- CNC / MIS / NRML: delivery / intraday / F&O carry-forward.
- PCR: put-call ratio of open interest. Max pain: the strike where option buyers lose the most at expiry.
- Lot: the fixed quantity F&O contracts trade in (NIFTY 65, BANKNIFTY 30).
- Paper trading: practice with pretend money at real prices.
