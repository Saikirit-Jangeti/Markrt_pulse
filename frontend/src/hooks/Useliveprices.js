import { useState, useEffect, useRef, useCallback } from 'react';
import { stockAPI } from '../services/api';

/**
 * useLivePrices
 * Polls /stocks/live every 10 seconds (pausing when browser tab is hidden)
 * so UI stays responsive without flooding the backend.
 */
export function useLivePrices(symbols = [], intervalMs = 10000) {
  const [prices, setPrices] = useState({});
  const [isLive, setIsLive] = useState(false);
  const intervalRef = useRef(null);
  const symbolsKey = symbols.join(',');

  const fetchPrices = useCallback(async () => {
    if (!symbols || symbols.length === 0) return;
    if (typeof document !== 'undefined' && document.hidden) return;
    try {
      const res = await stockAPI.getLivePrices(symbols);
      if (res.data?.prices) {
        setPrices(prev => ({ ...prev, ...res.data.prices }));
        setIsLive(true);
      }
    } catch (err) {
      setIsLive(false);
    }
  }, [symbolsKey]); // eslint-disable-line

  useEffect(() => {
    if (!symbols || symbols.length === 0) return;
    fetchPrices();
    intervalRef.current = setInterval(fetchPrices, intervalMs);
    return () => {
      if (intervalRef.current) clearInterval(intervalRef.current);
    };
  }, [symbolsKey, intervalMs]); // eslint-disable-line

  return { prices, isLive };
}

export function useSingleLivePrice(symbol, baseStock) {
  const { prices, isLive } = useLivePrices(symbol ? [symbol] : []);
  const liveData = prices[symbol];
  const liveStock = baseStock && liveData
    ? { ...baseStock, ...liveData }
    : baseStock;

  return { liveStock, isLive };
}
