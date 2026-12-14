"""Process-local cache primitives and legacy response compatibility."""

import hashlib
import time
from typing import Any, Dict, Optional
from dataclasses import dataclass
from threading import Lock
import logging

logger = logging.getLogger(__name__)


@dataclass
class CacheEntry:
    """Cache entry with metadata"""
    data: Any
    timestamp: float
    ttl: int
    access_count: int = 0
    last_access: float = 0.0
    
    def is_expired(self) -> bool:
        """Check if cache entry is expired"""
        return time.time() - self.timestamp > self.ttl
    
    def access(self) -> Any:
        """Access the cached data and update access metadata"""
        self.access_count += 1
        self.last_access = time.time()
        return self.data


class MemoryCache:
    """Thread-safe in-memory cache with TTL and LRU eviction"""
    
    def __init__(self, max_size: int = 1000, default_ttl: int = 300):
        self.max_size = max_size
        self.default_ttl = default_ttl
        self._cache: Dict[str, CacheEntry] = {}
        self._lock = Lock()
        self._stats = {
            "hits": 0,
            "misses": 0,
            "evictions": 0,
            "expired_removals": 0
        }
    
    def get(self, key: str) -> Optional[Any]:
        """Get value from cache"""
        with self._lock:
            if key not in self._cache:
                self._stats["misses"] += 1
                return None
            
            entry = self._cache[key]
            
            if entry.is_expired():
                del self._cache[key]
                self._stats["expired_removals"] += 1
                self._stats["misses"] += 1
                return None
            
            self._stats["hits"] += 1
            return entry.access()
    
    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """Set value in cache"""
        with self._lock:
            # Use default TTL if not specified
            cache_ttl = ttl if ttl is not None else self.default_ttl
            
            # Create cache entry
            entry = CacheEntry(
                data=value,
                timestamp=time.time(),
                ttl=cache_ttl
            )
            
            # Check if we need to evict entries
            if len(self._cache) >= self.max_size and key not in self._cache:
                self._evict_lru()
            
            self._cache[key] = entry
    
    def delete(self, key: str) -> bool:
        """Delete key from cache"""
        with self._lock:
            if key in self._cache:
                del self._cache[key]
                return True
            return False
    
    def clear(self) -> None:
        """Clear all cache entries"""
        with self._lock:
            self._cache.clear()
            self._stats = {
                "hits": 0,
                "misses": 0,
                "evictions": 0,
                "expired_removals": 0
            }
    
    def _evict_lru(self) -> None:
        """Evict least recently used entry"""
        if not self._cache:
            return
        
        # Find LRU entry
        lru_key = min(
            self._cache.keys(),
            key=lambda k: self._cache[k].last_access or self._cache[k].timestamp
        )
        
        del self._cache[lru_key]
        self._stats["evictions"] += 1
    
    def cleanup_expired(self) -> int:
        """Remove expired entries and return count removed"""
        with self._lock:
            expired_keys = [
                key for key, entry in self._cache.items()
                if entry.is_expired()
            ]
            
            for key in expired_keys:
                del self._cache[key]
            
            self._stats["expired_removals"] += len(expired_keys)
            return len(expired_keys)
    
    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics"""
        with self._lock:
            total_requests = self._stats["hits"] + self._stats["misses"]
            hit_rate = self._stats["hits"] / total_requests if total_requests > 0 else 0
            
            return {
                "size": len(self._cache),
                "max_size": self.max_size,
                "hit_rate": hit_rate,
                "total_requests": total_requests,
                **self._stats
            }


class IntelligentResponseCache:
    """Enhanced cache for intelligent error responses"""
    
    def __init__(self, ttl: int = 300):  # 5 minutes default
        self.cache = MemoryCache(max_size=2000, default_ttl=ttl)
        self.ttl = ttl
    
    def _generate_response_key(
        self, 
        error_message: str, 
        error_type: Optional[str] = None,
        provider_name: Optional[str] = None
    ) -> str:
        """Generate cache key for error response"""
        key_data = f"{error_message}:{error_type}:{provider_name}"
        return hashlib.md5(key_data.encode()).hexdigest()
    
    def get_cached_response(
        self, 
        error_message: str, 
        error_type: Optional[str] = None,
        provider_name: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Get cached intelligent response"""
        key = self._generate_response_key(error_message, error_type, provider_name)
        return self.cache.get(key)
    
    def cache_response(
        self, 
        error_message: str, 
        response: Dict[str, Any],
        error_type: Optional[str] = None,
        provider_name: Optional[str] = None,
        custom_ttl: Optional[int] = None
    ) -> None:
        """Cache intelligent response"""
        key = self._generate_response_key(error_message, error_type, provider_name)
        
        # Cache longer for common error types
        ttl = custom_ttl or self.ttl
        if response.get("category") in ["api_key_missing", "api_key_invalid", "authentication"]:
            ttl = 600  # 10 minutes for stable errors
        
        self.cache.set(key, response, ttl)
    
    def get_stats(self) -> Dict[str, Any]:
        """Get response cache statistics"""
        return self.cache.get_stats()


# Compatibility response cache retained pending #1565.
_response_cache: Optional[IntelligentResponseCache] = None


def get_response_cache() -> IntelligentResponseCache:
    """Get global intelligent response cache instance"""
    global _response_cache
    if _response_cache is None:
        _response_cache = IntelligentResponseCache()
    return _response_cache


