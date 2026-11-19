"""
Aventa HFT Pro 2026 - Spread Tracker
Monitor and save the highest spread detected
"""

import MetaTrader5 as mt5
import json
from datetime import datetime
from pathlib import Path
import time
import logging
from typing import Dict

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - [%(levelname)s] - %(message)s'
)
logger = logging.getLogger(__name__)

class SpreadTracker:
    """Track and monitor highest spread"""
    
    def __init__(self, mt5_path: str, symbol: str):
        """Initialize spread tracker"""
        self.mt5_path = mt5_path
        self.symbol = symbol
        self.mt5_initialized = False
        self.highest_spread = 0.0
        self.highest_spread_points = 0.0
        self.spread_history = []
        self.results_file = "spread_tracking_results.json"
        
    def initialize_mt5(self) -> bool:
        """Initialize MetaTrader 5"""
        try:
            if not mt5.initialize(path=self.mt5_path):
                logger.error(f"Failed to initialize MT5: {mt5.last_error()}")
                return False
            
            self.mt5_initialized = True
            logger.info("✓ MetaTrader 5 initialized")
            return True
        except Exception as e:
            logger.error(f"Error initializing MT5: {e}")
            return False
    
    def detect_highest_spread(self, duration_seconds: int = 300) -> Dict:
        """
        Detect highest spread during monitoring period
        
        Args:
            duration_seconds: How long to monitor (default 5 minutes)
            
        Returns:
            Dictionary with spread statistics
        """
        if not self.mt5_initialized:
            logger.error("MT5 not initialized")
            return {}
        
        logger.info(f"\n📊 Starting spread detection for {self.symbol}")
        logger.info(f"⏱️ Monitoring for {duration_seconds} seconds...")
        
        start_time = time.time()
        self.spread_history = []
        
        while time.time() - start_time < duration_seconds:
            try:
                # Get current tick
                tick = mt5.symbol_info_tick(self.symbol)
                if tick is None:
                    logger.warning(f"Could not get tick for {self.symbol}")
                    time.sleep(1)
                    continue
                
                # Calculate spread
                current_spread = tick.ask - tick.bid
                symbol_info = mt5.symbol_info(self.symbol)
                spread_points = current_spread / symbol_info.point if symbol_info else 0
                
                # Store in history
                self.spread_history.append({
                    'timestamp': datetime.now().isoformat(),
                    'bid': tick.bid,
                    'ask': tick.ask,
                    'spread': current_spread,
                    'spread_points': spread_points
                })
                
                # Check if highest
                if current_spread > self.highest_spread:
                    self.highest_spread = current_spread
                    self.highest_spread_points = spread_points
                    logger.info(f"🔝 NEW HIGHEST SPREAD DETECTED: {current_spread:.8f} ({spread_points:.2f} points)")
                
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Spread: {current_spread:.8f} ({spread_points:.2f} pts) | Highest: {self.highest_spread:.8f}")
                
                time.sleep(1)  # Check every 1 second
                
            except Exception as e:
                logger.error(f"Error during monitoring: {e}")
                time.sleep(1)
        
        return self._compile_results()
    
    def _compile_results(self) -> Dict:
        """Compile results statistics"""
        if not self.spread_history:
            return {}
        
        spreads = [h['spread'] for h in self.spread_history]
        spreads_points = [h['spread_points'] for h in self.spread_history]
        
        results = {
            'symbol': self.symbol,
            'detection_timestamp': datetime.now().isoformat(),
            'highest_spread': self.highest_spread,
            'highest_spread_points': self.highest_spread_points,
            'average_spread': sum(spreads) / len(spreads),
            'average_spread_points': sum(spreads_points) / len(spreads_points),
            'minimum_spread': min(spreads),
            'minimum_spread_points': min(spreads_points),
            'measurements_count': len(self.spread_history),
            'spread_history': self.spread_history
        }
        
        return results
    
    def save_results(self, results: Dict) -> bool:
        """Save spread tracking results to JSON file"""
        try:
            # Create output directory if needed
            output_dir = Path("spread_tracking")
            output_dir.mkdir(exist_ok=True)
            
            # Generate filename with timestamp
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = output_dir / f"spread_{self.symbol}_{timestamp}.json"
            
            # Save detailed results
            with open(filename, 'w') as f:
                json.dump(results, f, indent=4)
            
            logger.info(f"✓ Results saved to: {filename}")
            
            # Also update summary file
            self._update_summary(results)
            
            return True
            
        except Exception as e:
            logger.error(f"Error saving results: {e}")
            return False
    
    def _update_summary(self, results: Dict) -> bool:
        """Update summary file with latest results"""
        try:
            summary_file = Path("spread_tracking") / "spread_summary.json"
            
            # Load existing summary
            summary = {}
            if summary_file.exists():
                with open(summary_file, 'r') as f:
                    summary = json.load(f)
            
            # Add/update entry for symbol
            if self.symbol not in summary:
                summary[self.symbol] = []
            
            # Add new record (with default for average_spread if missing)
            summary[self.symbol].append({
                'timestamp': results['detection_timestamp'],
                'highest_spread': results['highest_spread'],
                'highest_spread_points': results['highest_spread_points'],
                'average_spread': results.get('average_spread', results['highest_spread']),  # ✅ FIX: Safe default
                'average_spread_points': results.get('average_spread_points', results['highest_spread_points']),
                'measurements': results['measurements_count']
            })
            
            # Keep only last 100 records per symbol
            summary[self.symbol] = summary[self.symbol][-100:]
            
            # Save summary
            with open(summary_file, 'w') as f:
                json.dump(summary, f, indent=4)
            
            logger.info(f"✓ Summary updated: {summary_file}")
            return True
            
        except Exception as e:
            logger.error(f"Error updating summary: {e}")
            return False
    
    def get_all_highest_spreads(self) -> Dict:
        """Get all tracked highest spreads from summary"""
        try:
            summary_file = Path("spread_tracking") / "spread_summary.json"
            
            if not summary_file.exists():
                logger.warning("No spread tracking summary found")
                return {}
            
            with open(summary_file, 'r') as f:
                summary = json.load(f)
            
            # Find overall highest
            all_highest = {}
            for symbol, records in summary.items():
                if records:
                    highest = max(records, key=lambda x: x['highest_spread'])
                    all_highest[symbol] = highest
            
            return all_highest
            
        except Exception as e:
            logger.error(f"Error reading summary: {e}")
            return {}
    
    def cleanup_mt5(self):
        """Cleanup MT5 connection"""
        if self.mt5_initialized:
            mt5.shutdown()
            logger.info("MT5 connection closed")


def main():
    """Main function"""
    import sys
    
    # Default values
    mt5_path = r"C:\Program Files\MetaTrader 5\terminal64.exe"  # Adjust path as needed
    symbol = "BTCUSD.futu"
    duration = 300  # 5 minutes default
    
    # Parse arguments
    if len(sys.argv) > 1:
        mt5_path = sys.argv[1]
    if len(sys.argv) > 2:
        symbol = sys.argv[2]
    if len(sys.argv) > 3:
        duration = int(sys.argv[3])
    
    # Create tracker
    tracker = SpreadTracker(mt5_path, symbol)
    
    if not tracker.initialize_mt5():
        logger.error("Failed to initialize MT5")
        return
    
    try:
        # Run detection
        results = tracker.detect_highest_spread(duration)
        
        if results:
            # Display results
            logger.info("\n" + "="*60)
            logger.info(f"📊 SPREAD DETECTION RESULTS - {symbol}")
            logger.info("="*60)
            logger.info(f"Highest Spread: {results['highest_spread']:.8f}")
            logger.info(f"Highest Spread (Points): {results['highest_spread_points']:.2f}")
            logger.info(f"Average Spread: {results['average_spread']:.8f}")
            logger.info(f"Average Spread (Points): {results['average_spread_points']:.2f}")
            logger.info(f"Minimum Spread: {results['minimum_spread']:.8f}")
            logger.info(f"Measurements: {results['measurements_count']}")
            logger.info("="*60 + "\n")
            
            # Save results
            tracker.save_results(results)
            
            # Display all tracked spreads
            all_spreads = tracker.get_all_highest_spreads()
            if all_spreads:
                logger.info("\n📈 ALL TRACKED HIGHEST SPREADS:")
                for sym, data in all_spreads.items():
                    logger.info(f"  {sym}: {data['highest_spread']:.8f} ({data['highest_spread_points']:.2f} pts)")
        else:
            logger.error("No results obtained")
            
    finally:
        tracker.cleanup_mt5()


if __name__ == "__main__":
    main()
