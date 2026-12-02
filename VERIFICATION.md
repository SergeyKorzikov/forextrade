# Verification

- 23 Python and local HTTP integration tests passed with synthetic market and account snapshots.
- Dashboard JavaScript passed syntax checking. Browser rendering remains unverified in this environment.
- MetaEditor compilation, demo fills, and broker-side protection remain unverified.
- The historical figures in the README come from the archived strategy backtest. The packaged MT5 bridge was developed separately. See the README for the broker validation plan.

The bridge uses WebRequest for local communication. MT5 Strategy Tester does not support WebRequest, so an offline replay is required for this architecture. [MQL5 documentation](https://www.mql5.com/en/docs/network/webrequest)
