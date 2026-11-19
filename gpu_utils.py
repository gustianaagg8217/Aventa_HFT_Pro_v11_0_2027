"""
GPU Utilities for Aventa HFT Pro 2026
Handles GPU detection, management, and CPU fallback mechanisms
"""

import torch
import logging
from typing import Tuple, Optional
import numpy as np

logger = logging.getLogger(__name__)


class GPUManager:
    """
    Manages GPU/CPU device selection with automatic fallback.
    Features:
    - Detects available GPU devices
    - Monitors GPU memory usage
    - Provides automatic CPU fallback
    - Thread-safe device management
    """
    
    def __init__(self):
        self._device = None
        self._has_gpu = False
        self._gpu_index = 0
        self._available_gpus = []
        self._initialize_device()
    
    def _initialize_device(self):
        """Initialize GPU detection and device selection"""
        try:
            # Check if CUDA is available
            if torch.cuda.is_available():
                self._has_gpu = True
                self._available_gpus = list(range(torch.cuda.device_count()))
                self._gpu_index = 0  # Default to first GPU
                
                # Log GPU information
                for idx in self._available_gpus:
                    gpu_name = torch.cuda.get_device_name(idx)
                    gpu_props = torch.cuda.get_device_properties(idx)
                    total_memory = gpu_props.total_memory / (1024 ** 3)  # Convert to GB
                    logger.info(f"✅ GPU {idx} available: {gpu_name} ({total_memory:.2f} GB)")
                
                self._device = torch.device(f"cuda:{self._gpu_index}")
                logger.info(f"🎯 Using GPU: {torch.cuda.get_device_name(self._gpu_index)}")
            else:
                self._has_gpu = False
                self._device = torch.device("cpu")
                logger.warning("⚠️  No GPU detected! Falling back to CPU (slower processing)")
        except Exception as e:
            logger.error(f"❌ GPU initialization error: {e}")
            self._has_gpu = False
            self._device = torch.device("cpu")
    
    @property
    def device(self) -> torch.device:
        """Get current device (cuda or cpu)"""
        return self._device
    
    @property
    def device_name(self) -> str:
        """Get readable device name"""
        if self._has_gpu:
            return f"GPU: {torch.cuda.get_device_name(self._gpu_index)}"
        return "CPU"
    
    @property
    def has_gpu(self) -> bool:
        """Check if GPU is available"""
        return self._has_gpu
    
    @property
    def available_gpus(self) -> list:
        """Get list of available GPU indices"""
        return self._available_gpus
    
    def get_gpu_memory_usage(self, gpu_index: Optional[int] = None) -> Tuple[float, float]:
        """
        Get GPU memory usage in GB
        Returns: (used_memory, total_memory)
        """
        if not self._has_gpu:
            return 0.0, 0.0
        
        if gpu_index is None:
            gpu_index = self._gpu_index
        
        try:
            if gpu_index >= torch.cuda.device_count():
                return 0.0, 0.0
            
            # Get current GPU memory
            allocated = torch.cuda.memory_allocated(gpu_index) / (1024 ** 3)  # GB
            reserved = torch.cuda.memory_reserved(gpu_index) / (1024 ** 3)    # GB
            
            return allocated, reserved
        except Exception as e:
            logger.error(f"GPU memory check error: {e}")
            return 0.0, 0.0
    
    def get_gpu_load(self, gpu_index: Optional[int] = None) -> float:
        """
        Get GPU load percentage (0-100)
        Note: This is based on memory allocation, not actual compute load
        """
        if not self._has_gpu:
            return 0.0
        
        if gpu_index is None:
            gpu_index = self._gpu_index
        
        try:
            if gpu_index >= torch.cuda.device_count():
                return 0.0
            
            allocated = torch.cuda.memory_allocated(gpu_index)
            total = torch.cuda.get_device_properties(gpu_index).total_memory
            
            return (allocated / total) * 100.0
        except Exception as e:
            logger.error(f"GPU load check error: {e}")
            return 0.0
    
    def switch_gpu(self, gpu_index: int) -> bool:
        """
        Switch to a different GPU
        Returns: True if successful, False otherwise
        """
        if not self._has_gpu:
            logger.warning("No GPU available, cannot switch")
            return False
        
        if gpu_index not in self._available_gpus:
            logger.error(f"GPU {gpu_index} not available")
            return False
        
        try:
            torch.cuda.set_device(gpu_index)
            self._gpu_index = gpu_index
            self._device = torch.device(f"cuda:{gpu_index}")
            logger.info(f"🔄 Switched to GPU {gpu_index}: {torch.cuda.get_device_name(gpu_index)}")
            return True
        except Exception as e:
            logger.error(f"Failed to switch GPU: {e}")
            return False
    
    def enable_cudnn_benchmarking(self, enabled: bool = True):
        """
        Enable/disable cuDNN auto benchmarking for faster operations
        Set enabled=False if random variability is a problem
        """
        if self._has_gpu:
            torch.backends.cudnn.benchmark = enabled
            logger.info(f"cuDNN benchmarking: {'Enabled' if enabled else 'Disabled'}")
    
    def clear_cache(self):
        """Clear GPU cache to free memory"""
        if self._has_gpu:
            try:
                torch.cuda.empty_cache()
                logger.info("✅ GPU cache cleared")
            except Exception as e:
                logger.error(f"Error clearing GPU cache: {e}")
    
    def get_device_info(self) -> dict:
        """Get comprehensive device information"""
        info = {
            'has_gpu': self._has_gpu,
            'device_name': self.device_name,
            'device_type': 'GPU' if self._has_gpu else 'CPU',
            'available_gpus': self._available_gpus,
            'current_gpu_index': self._gpu_index if self._has_gpu else -1,
        }
        
        if self._has_gpu:
            allocated, reserved = self.get_gpu_memory_usage()
            total_memory = torch.cuda.get_device_properties(self._gpu_index).total_memory / (1024 ** 3)
            
            info.update({
                'gpu_memory_allocated_gb': round(allocated, 2),
                'gpu_memory_reserved_gb': round(reserved, 2),
                'gpu_total_memory_gb': round(total_memory, 2),
                'gpu_load_percent': round(self.get_gpu_load(), 2),
                'cuda_version': torch.version.cuda,
                'cudnn_version': torch.backends.cudnn.version(),
            })
        
        return info
    
    def print_device_info(self):
        """Print device information to logger"""
        info = self.get_device_info()
        
        logger.info("=" * 60)
        logger.info("🖥️  DEVICE INFORMATION")
        logger.info("=" * 60)
        logger.info(f"Device Type: {info['device_type']}")
        logger.info(f"Device Name: {info['device_name']}")
        
        if info['has_gpu']:
            logger.info(f"CUDA Version: {info['cuda_version']}")
            logger.info(f"cuDNN Version: {info['cudnn_version']}")
            logger.info(f"Available GPUs: {len(info['available_gpus'])}")
            logger.info(f"Current GPU: {info['current_gpu_index']}")
            logger.info(f"GPU Memory: {info['gpu_memory_allocated_gb']}/{info['gpu_total_memory_gb']} GB (allocated/total)")
            logger.info(f"GPU Load: {info['gpu_load_percent']}%")
        else:
            logger.info("Processing Unit: CPU only")
        
        logger.info("=" * 60)


class GPUOptimizer:
    """
    Provides GPU optimization utilities for neural network training and inference
    """
    
    def __init__(self, gpu_manager: GPUManager):
        self.gpu_manager = gpu_manager
        self.device = gpu_manager.device
    
    def move_to_device(self, data: torch.Tensor) -> torch.Tensor:
        """Move tensor to appropriate device (GPU/CPU)"""
        try:
            return data.to(self.device)
        except Exception as e:
            logger.error(f"Error moving data to device: {e}")
            return data
    
    def move_model_to_device(self, model: torch.nn.Module) -> torch.nn.Module:
        """Move model to appropriate device"""
        try:
            return model.to(self.device)
        except Exception as e:
            logger.error(f"Error moving model to device: {e}")
            return model
    
    def optimize_for_inference(self, model: torch.nn.Module) -> torch.nn.Module:
        """Optimize model for inference"""
        try:
            model.eval()  # Set to evaluation mode
            
            if self.gpu_manager.has_gpu:
                # Enable gradient checkpointing if available
                if hasattr(model, 'gradient_checkpointing_enable'):
                    model.gradient_checkpointing_enable()
                
                # Set to half precision for faster inference (if supported)
                # model = model.half()  # Uncomment for fp16 inference
            
            return model
        except Exception as e:
            logger.error(f"Error optimizing model: {e}")
            return model
    
    def get_optimal_batch_size(self, max_memory_gb: float = 4.0) -> int:
        """
        Estimate optimal batch size based on available memory
        max_memory_gb: Maximum GPU memory to use (default 4GB)
        """
        if not self.gpu_manager.has_gpu:
            return 32  # Conservative default for CPU
        
        try:
            allocated, reserved = self.gpu_manager.get_gpu_memory_usage()
            available = self.gpu_manager.get_device_properties(self.gpu_manager._gpu_index).total_memory / (1024 ** 3) - reserved
            available = min(available, max_memory_gb)
            
            # Estimate: ~20MB per sample at 128 features
            # This is a rough estimate and should be tuned per model
            sample_size_mb = 0.02  # 20KB per sample
            optimal_batch_size = max(1, int(available * 1024 / sample_size_mb))
            
            return min(optimal_batch_size, 512)  # Cap at 512
        except Exception as e:
            logger.error(f"Error calculating optimal batch size: {e}")
            return 32


# Global GPU Manager instance
_gpu_manager = None


def get_gpu_manager() -> GPUManager:
    """Get or create global GPU manager instance"""
    global _gpu_manager
    if _gpu_manager is None:
        _gpu_manager = GPUManager()
    return _gpu_manager


def get_device() -> torch.device:
    """Get the current device (GPU or CPU)"""
    return get_gpu_manager().device


def is_gpu_available() -> bool:
    """Check if GPU is available"""
    return get_gpu_manager().has_gpu


def get_device_info() -> dict:
    """Get device information"""
    return get_gpu_manager().get_device_info()


def print_device_info():
    """Print device information"""
    get_gpu_manager().print_device_info()


# Helper function for numpy arrays to GPU tensors
def numpy_to_gpu(arr: np.ndarray) -> torch.Tensor:
    """Convert numpy array to GPU tensor (or CPU tensor if GPU not available)"""
    device = get_device()
    try:
        tensor = torch.from_numpy(arr).float()
        return tensor.to(device)
    except Exception as e:
        logger.error(f"Error converting numpy to GPU: {e}")
        return torch.from_numpy(arr).float()


# Helper function for GPU tensors to numpy
def gpu_to_numpy(tensor: torch.Tensor) -> np.ndarray:
    """Convert GPU tensor to numpy array"""
    try:
        return tensor.detach().cpu().numpy()
    except Exception as e:
        logger.error(f"Error converting GPU tensor to numpy: {e}")
        return tensor.numpy()
