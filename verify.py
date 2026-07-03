import ccxt, os
from dotenv import load_dotenv
load_dotenv()
ex = ccxt.binance({
    'apiKey': os.getenv('BINANCE_TESTNET_API_KEY'),
    'secret': os.getenv('BINANCE_TESTNET_SECRET'),
    'options': {'adjustForTimeDifference': True},
})
ex.set_sandbox_mode(True)
bal = ex.fetch_balance()['total']
print({k: v for k, v in bal.items() if v > 0})
