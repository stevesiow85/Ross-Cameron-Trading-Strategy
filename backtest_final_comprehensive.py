#!/usr/bin/env python3
"""
ROSS CAMERON STRATEGY - FINAL COMPREHENSIVE BACKTEST
- 3,838 US tickers scanned
- Real catalyst detection
- Entry/exit rules with position sizing
- Only highest conviction setups (5x volume + EMA + RSI + catalyst)
"""

import yfinance as yf
import pandas as pd
import numpy as np
import logging
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Import catalyst and entry/exit modules
import sys
sys.path.insert(0, str(Path(__file__).parent))
from src_catalyst_detector import CatalystDetector, EntryExitRules

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)

# Load all 3,838 tickers
with open('all_us_tickers_comprehensive.json', 'r') as f:
    ticker_data = json.load(f)
    ALL_TICKERS = ticker_data['tickers']

logger.info("Loaded {} US tickers for comprehensive scan".format(len(ALL_TICKERS)))

# Configuration
LOOKBACK_DAYS = 8  # Yahoo Finance 1m data limit
START_DATE = (datetime.now() - timedelta(days=LOOKBACK_DAYS)).strftime('%Y-%m-%d')
END_DATE = datetime.now().strftime('%Y-%m-%d')
CACHE_DIR = Path('data/minute_cache')
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Quality scorer (same as before)
class RossQualityScorer:
    def __init__(self):
        # VOLUME THRESHOLDS (Ross Cameron method):
        # - 2x volume: Entry-level (Ross's minimum)
        # - 5x volume: High-conviction preferred (USER CHOICE to be stricter than Ross)
        self.min_volume_ratio = 5.0  # User-selected strict threshold for fewer, higher-quality trades
        self.entry_level_volume = 2.0  # Ross's documented entry-level threshold
        self.weights = {
            'volume': 0.30,       # Volume indicates real catalyst
            'gap': 0.25,          # Gap size (Ross prefers 4%+)
            'ema_trend': 0.20,    # Bullish momentum (9 EMA > 20 EMA)
            'rsi': 0.15,          # Momentum (RSI < 80, not overbought)
            'pattern': 0.10       # Chart pattern (tight consolidation)
        }

    def score_candidate(self, symbol, minute_data, daily_data) -> Tuple:
        try:
            if minute_data is None or len(minute_data) < 60:
                return None, None

            filters = {}
            current_price = minute_data['close'].iloc[-1]
            prev_close = daily_data['close'].iloc[-2] if len(daily_data) >= 2 else 0

            if prev_close > 0:
                gap_pct = (current_price - prev_close) / prev_close
            else:
                gap_pct = 0

            # Gap scoring (Ross: 4% minimum, 8%+ is excellent)
            gap_score = min(abs(gap_pct) / 0.08, 1.0)  # 8% = max score, 4% = 0.5
            filters['gap_pct'] = round(gap_pct, 4)
            filters['gap_score'] = round(gap_score, 2)

            # VOLUME
            current_vol = minute_data['volume'].iloc[-60:].sum() if len(minute_data) >= 60 else 0
            avg_vol_daily = daily_data['volume'].mean()
            volume_ratio = current_vol / (avg_vol_daily * 0.1) if avg_vol_daily > 0 else 0
            volume_score = min(volume_ratio / 10.0, 1.0)
            filters['volume_ratio'] = round(volume_ratio, 2)
            filters['volume_score'] = round(volume_score, 2)

            if volume_ratio < self.min_volume_ratio:
                return None, None

            # EMA TREND (HARD REQUIREMENT)
            if len(minute_data) >= 20:
                ema9 = minute_data['close'].ewm(span=9).mean().iloc[-1]
                ema20 = minute_data['close'].ewm(span=20).mean().iloc[-1]
                trend_score = 1.0 if ema9 > ema20 else 0.0
                filters['ema9'] = round(ema9, 2)
                filters['ema20'] = round(ema20, 2)
                filters['trend_score'] = trend_score

                if ema9 <= ema20:
                    return None, None
            else:
                return None, None

            # RSI (HARD REQUIREMENT)
            if len(minute_data) >= 14:
                delta = minute_data['close'].diff()
                gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
                loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
                rs = gain / loss if loss.iloc[-1] > 0 else 0
                rsi = 100 - (100 / (1 + rs.iloc[-1])) if rs.iloc[-1] > 0 else 0
                rsi_score = 1.0 if rsi < 80 else 0.0
                filters['rsi'] = round(rsi, 1)
                filters['rsi_score'] = rsi_score

                if rsi >= 80:
                    return None, None
            else:
                return None, None

            # PATTERN (tight consolidation)
            if len(minute_data) >= 5:
                last_5_high = minute_data['high'].iloc[-5:].max()
                last_5_low = minute_data['low'].iloc[-5:].min()
                pattern_range = (last_5_high - last_5_low) / current_price if current_price > 0 else 1
                pattern_score = 1.0 if pattern_range < 0.03 else 0.5
                filters['pattern_score'] = round(pattern_score, 2)
            else:
                pattern_score = 0.0
                filters['pattern_score'] = 0.0

            # WEIGHTED SCORE
            total_weight = sum(self.weights.values())
            quality_score = (
                volume_score * self.weights['volume'] +
                gap_score * self.weights['gap'] +
                trend_score * self.weights['ema_trend'] +
                rsi_score * self.weights['rsi'] +
                pattern_score * self.weights['pattern']
            ) / total_weight

            filters['price'] = round(current_price, 2)
            filters['price_in_range'] = 2.0 <= current_price < 20.0

            return round(quality_score, 3), filters

        except Exception as e:
            logger.debug("{}: scoring error - {}".format(symbol, str(e)))
            return None, None


def download_minute_data(symbol, start_date, end_date, cache_dir):
    """Download 1-minute data with caching"""
    cache_file = cache_dir / "{}_1m.csv".format(symbol)

    if cache_file.exists():
        try:
            return pd.read_csv(cache_file, index_col=0, parse_dates=True)
        except:
            pass

    try:
        data = yf.download(symbol, start=start_date, end=end_date, interval='1m', progress=False, timeout=10)
        if data is not None and len(data) > 0:
            if isinstance(data.columns, pd.MultiIndex):
                data.columns = [col[0] for col in data.columns]
            data.columns = [c.lower() for c in data.columns]
            data.to_csv(cache_file)
            return data
    except:
        pass

    return None


def download_daily_data(symbol, cache_dir):
    """Download daily data for volume baseline"""
    cache_file = cache_dir / "{}_daily.csv".format(symbol)

    if cache_file.exists():
        try:
            return pd.read_csv(cache_file, index_col=0, parse_dates=True)
        except:
            pass

    try:
        data = yf.download(symbol, period='1mo', progress=False, timeout=10)
        if data is not None and len(data) > 0:
            if isinstance(data.columns, pd.MultiIndex):
                data.columns = [col[0] for col in data.columns]
            data.columns = [c.lower() for c in data.columns]
            data.to_csv(cache_file)
            return data
    except:
        pass

    return None


def run_comprehensive_backtest():
    """Scan all 3,838 tickers for high-conviction setups"""
    logger.info("="*80)
    logger.info("ROSS CAMERON - FINAL COMPREHENSIVE BACKTEST")
    logger.info("Tickers: {} | Period: {} to {} | Interval: 1-minute".format(
        len(ALL_TICKERS), START_DATE, END_DATE))
    logger.info("="*80)

    scorer = RossQualityScorer()
    catalyst_detector = CatalystDetector()
    entry_rules = EntryExitRules()

    results = {
        'trade_setups': [],
        'high_quality_candidates': [],
        'summary': {}
    }

    downloaded = 0
    scored = 0
    catalyst_confirmed = 0
    entry_signals = 0
    failed = 0

    for idx, symbol in enumerate(ALL_TICKERS, 1):
        if idx % 200 == 0:
            logger.info("[{}/{}] Downloaded: {}, Scored: {}, Catalyst: {}, Signals: {}".format(
                idx, len(ALL_TICKERS), downloaded, scored, catalyst_confirmed, entry_signals))

        # Download data
        minute_data = download_minute_data(symbol, START_DATE, END_DATE, CACHE_DIR)
        if minute_data is None:
            failed += 1
            continue

        downloaded += 1

        # Daily data for volume baseline
        daily_data = download_daily_data(symbol, CACHE_DIR)
        if daily_data is None:
            continue

        # Score candidate
        score, filters = scorer.score_candidate(symbol, minute_data, daily_data)
        if score is None:
            continue

        scored += 1

        # Detect catalyst
        catalyst_info = catalyst_detector.detect_catalyst(
            symbol,
            filters['volume_ratio'],
            filters['gap_pct']
        )

        if catalyst_info['has_catalyst']:
            catalyst_confirmed += 1

            # Get entry signal
            entry_signal = entry_rules.get_entry_signal(
                symbol=symbol,
                price=filters['price'],
                gap_pct=filters['gap_pct'],
                volume_ratio=filters['volume_ratio'],
                ema_trend=filters['ema9'] > filters['ema20'],
                rsi=filters['rsi'],
                catalyst_strength=catalyst_info['catalyst_strength']
            )

            if entry_signal['entry_valid']:
                entry_signals += 1

                # Calculate exits
                exits = entry_rules.get_exit_levels(
                    entry_signal['entry_price'],
                    entry_signal['stop_price']
                )

                trade_setup = {
                    'symbol': symbol,
                    'quality_score': score,
                    'entry_price': entry_signal['entry_price'],
                    'stop_price': entry_signal['stop_price'],
                    'target_price': entry_signal['target_price'],
                    'exits': exits,
                    'gap_pct': round(filters['gap_pct'], 4),
                    'volume_ratio': round(filters['volume_ratio'], 2),
                    'rsi': round(filters['rsi'], 1),
                    'catalyst': catalyst_info['catalyst_type'],
                    'catalyst_strength': catalyst_info['catalyst_strength'],
                    'catalyst_confidence': catalyst_info['confidence'],
                    'risk_reward_ratio': round(
                        (entry_signal['target_price'] - entry_signal['entry_price']) /
                        (entry_signal['entry_price'] - entry_signal['stop_price']), 2
                    ) if entry_signal['entry_price'] > entry_signal['stop_price'] else 0
                }

                results['trade_setups'].append(trade_setup)

        else:
            # Store high-quality candidates without catalyst
            candidate = {
                'symbol': symbol,
                'quality_score': score,
                'gap_pct': round(filters['gap_pct'], 4),
                'volume_ratio': round(filters['volume_ratio'], 2),
                'rsi': round(filters['rsi'], 1),
                'price': filters['price'],
                'catalyst_status': 'no_catalyst'
            }
            results['high_quality_candidates'].append(candidate)

    # Sort and report
    results['trade_setups'].sort(key=lambda x: x['quality_score'], reverse=True)
    results['high_quality_candidates'].sort(key=lambda x: x['quality_score'], reverse=True)

    results['summary'] = {
        'total_tickers_scanned': len(ALL_TICKERS),
        'successfully_downloaded': downloaded,
        'successfully_scored': scored,
        'with_catalyst': catalyst_confirmed,
        'entry_signals_generated': entry_signals,
        'failed_downloads': failed,
        'high_quality_candidates_no_catalyst': len(results['high_quality_candidates'])
    }

    # Report
    logger.info("\n" + "="*80)
    logger.info("COMPREHENSIVE BACKTEST RESULTS")
    logger.info("="*80)
    logger.info("\nScan Summary:")
    logger.info("  Total tickers: {}".format(len(ALL_TICKERS)))
    logger.info("  Downloaded: {}".format(downloaded))
    logger.info("  Scored: {}".format(scored))
    logger.info("  With catalyst: {}".format(catalyst_confirmed))
    logger.info("  Entry signals: {}".format(entry_signals))
    logger.info("  Failed: {}".format(failed))

    logger.info("\nTRADE SETUPS ({} total):".format(len(results['trade_setups'])))
    for idx, setup in enumerate(results['trade_setups'][:20], 1):
        logger.info("  {}. {} | Score: {:.3f} | Gap: {:.1%} | Vol: {:.1f}x | Catalyst: {} ({})".format(
            idx, setup['symbol'], setup['quality_score'], setup['gap_pct'],
            setup['volume_ratio'], setup['catalyst'], setup['catalyst_confidence']
        ))
        logger.info("     Entry: ${:.2f} | Stop: ${:.2f} | Target: ${:.2f} | R:R: {:.1f}:1".format(
            setup['entry_price'], setup['stop_price'], setup['target_price'],
            setup['risk_reward_ratio']
        ))

    logger.info("\nHigh-Quality Candidates Without Catalyst ({} total):".format(
        len(results['high_quality_candidates'])))
    for idx, cand in enumerate(results['high_quality_candidates'][:10], 1):
        logger.info("  {}. {} | Score: {:.3f} | Gap: {:.1%} | Vol: {:.1f}x | Price: ${:.2f}".format(
            idx, cand['symbol'], cand['quality_score'], cand['gap_pct'],
            cand['volume_ratio'], cand['price']
        ))

    # Save results
    output_file = 'backtest_final_results.json'
    with open(output_file, 'w') as f:
        json.dump(results, f, indent=2)

    logger.info("\n[OK] Results saved to {}".format(output_file))
    logger.info("="*80)

    return results


if __name__ == '__main__':
    results = run_comprehensive_backtest()
