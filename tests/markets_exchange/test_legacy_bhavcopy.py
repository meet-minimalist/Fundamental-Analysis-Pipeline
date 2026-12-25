from datetime import date

from stockintel.markets.india.exchange_common import parse_nse_legacy_bhavcopy


def test_old_bhavcopy_format():
    csv = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
           "ITI,BE,1,1,1,1,1,1,1,1,03-JAN-2022,1,INE248A01017,\n"
           "ITI,EQ,118.5,121,117,119.4,119,118.2,1000,119400,03-JAN-2022,55,INE248A01017,\n"
           "1018GS2026,GS,95,95,95,95,95,100,10,950,03-JAN-2022,1,IN0020010081,\n")
    bars = parse_nse_legacy_bhavcopy(csv.encode())
    assert len(bars) == 1  # the government bond is not a share; EQ is preferred to BE
    b = bars[0]
    assert (b.symbol, b.trade_date, b.close, b.prev_close, b.volume, b.trades) == (
        "ITI", date(2022, 1, 3), 119.4, 118.2, 1000, 55)
