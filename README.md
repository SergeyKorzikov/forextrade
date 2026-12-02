# Forex H1 for MetaTrader 5

An automated trading prototype that separates signal generation from broker execution. A Python controller evaluates closed hourly candles and sets a risk budget. An MQL5 Expert Advisor receives instructions over localhost, sizes the order using broker specifications, and submits the trade with broker-side stop loss and take profit. A local dashboard displays the connection, signals, and order journal.

The strategy trades returns through EMA20 in the direction of EMA20 versus EMA50. It uses a 1.5 × ATR(14) stop and a 2R target. The default configuration starts in signals-only mode with a 0.5% risk setting. Order IDs and a persistent journal support reconciliation after connection loss or restart.

## Historical backtest

Archived H1 strategy run, January 2019 to September 2026 signal dates. The baseline uses EMA20/50, a stop of 1.5 ATR, a target of 2R, a 15-minute entry window, a minimum stop distance of 0.35% of price, and modeled costs. Each market was tested separately. R is the initial price risk of one trade.

| Instrument | Closed trades | Mean R per trade | Total R |
|:--|--:|--:|--:|
| EURUSD | 62 | +0.260 | +16.12 |
| GBPUSD | 110 | −0.269 | −29.58 |
| XAUUSD | 773 | −0.129 | −99.38 |
| XAGUSD | 1,127 | −0.382 | −430.26 |
| NAS100 | 895 | −0.127 | −114.07 |
| GER40 | 745 | −0.175 | −130.56 |

EURUSD was the only positive baseline market and averaged fewer than one closed trade per month over the full window. An exploratory 24-hour Bollinger Band filter returned **+18.31R over 57 EURUSD trades**, with a **9.55R drawdown measured on closed trades**. The latest segment contained only 10 trades. The filter is disabled by default.

These figures are from the archived offline strategy research. The published MT5 prototype has separate execution and risk controls, and its trades have yet to be replayed and reconciled against this backtest. The archive used modeled costs and previously explored history. It did not simulate prop-account rules, position sizing, or payouts. See [archived summary data](backtest/summary.csv).

## Run the prototype

1. Install Python 3.10 or later. Run `start-windows.bat` or `python app.py` from the repo root. No pip dependencies are required. On macOS, use `python3 app.py`. MT5 connectivity under Wine has yet to be validated.
2. To use the English MetaTrader interface, open **View → Languages → English** and restart the terminal if prompted. The bot dashboard and Expert Advisor messages are in English.
3. In MT5, open **File → Open Data Folder** and copy `mt5/ForexH1Bridge.mq5` into `MQL5/Experts`. Open it in MetaEditor and compile with **F7**. The repository provides the MQL5 source.
4. Under **Tools → Options → Expert Advisors**, allow WebRequest for `http://127.0.0.1:8765`. Run Python and MT5 on the same machine.
5. Attach one instance per symbol and set `ConnectionToken` from the dashboard. Use the exact names from **Market Watch**. Wait for the terminal to load 500 closed H1 bars for each symbol.
6. On a demo account, enable **Algo Trading**, set `AllowTrading=true`, and select **Demo trading** in the dashboard to test execution. Set `RoundTurnCommissionPerLot` in the account currency using the broker's round-trip commission.

Run `python -m unittest discover -s tests -v` to check the Python strategy and HTTP flow. Use `python export_journal.py` to export the local execution journal. Keep the generated `data/` directory and connection key private.

## What needs validation on broker data

- Replay each symbol using historical bid/ask ticks. Check H1 session boundaries, entry eligibility, spreads at entry, and the order of stop and target hits within a bar.
- Use the broker's actual commissions, swaps, slippage, minimum lot, contract specifications, and margin requirements. Compare order sizing and fills against the MT5 journal.
- Run a forward demo with frozen parameters. Measure trade frequency, drawdown and live-versus-replay differences before drawing conclusions about stability.
- Match the prop firm's actual daily reset time and drawdown formula, including floating P&L and any trailing limits. The current daily baseline comes from the first snapshot of the broker day. Current limits block new entries.
- Compile the EA in MetaEditor and verify end-to-end demo execution, including broker-side SL/TP and restart reconciliation. The 23 passing Python/HTTP tests use synthetic inputs.

[Verification details](VERIFICATION.md)
