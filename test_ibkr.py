"""
HYDRA — Test IBKR Connection (Python 3.14 compatible)
"""
import sys
import asyncio
print(f"Python: {sys.version}")

async def test_connection():
    """Connect using native async — works with Python 3.14."""
    from ib_async import IB

    ib = IB()
    print("Connecting to TWS on 127.0.0.1:7497 ...")

    try:
        await ib.connectAsync('127.0.0.1', 7497, clientId=99)

        if ib.isConnected():
            accounts = ib.managedAccounts()
            print(f"\n✅ CONNECTED! Account: {accounts}")

            positions = ib.positions()
            print(f"\nPositions ({len(positions)}):")
            for pos in positions:
                print(f"  {pos.contract.symbol}: {pos.position} shares @ ${pos.avgCost:.2f}")

            ib.disconnect()
            print("\nTWS connection works! The bot will connect fine.")
        else:
            print("ERROR: Connected but isConnected() returned False")
    except Exception as e:
        print(f"\n❌ Connection FAILED: {e}")
        print("\nChecklist:")
        print("  1. Is TWS open and logged in?")
        print("  2. API Settings: Enable ActiveX = checked, Port = 7497")
        print("  3. Try restarting TWS")

try:
    asyncio.run(test_connection())
except RuntimeError as e:
    if "cannot be called from a running event loop" in str(e):
        import nest_asyncio
        nest_asyncio.apply()
        loop = asyncio.get_event_loop()
        loop.run_until_complete(test_connection())
    else:
        raise
