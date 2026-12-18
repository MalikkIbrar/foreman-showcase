import asyncio
import logging
from typing import AsyncIterator, Optional

logger = logging.getLogger(__name__)


class SafeEventBridge:
    """Thread-safe event bridge for SDK worker events to WebSocket"""
    
    def __init__(self, maxsize: int = 500):
        self.maxsize = maxsize
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue] = None
        self._flood_count = 0
        self._buffer: list = []  # Buffer events before WebSocket connects
        self._buffer_max = 100
    
    def attach_to_connection(self):
        """MUST be called from within async WebSocket handler"""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=self.maxsize)
        
        # Flush buffered events to queue
        if self._buffer:
            logger.info(f"SafeEventBridge attached, flushing {len(self._buffer)} buffered events")
            for event in self._buffer:
                try:
                    self._queue.put_nowait(event)
                except asyncio.QueueFull:
                    logger.warning("Queue full while flushing buffer")
                    break
            self._buffer.clear()
        else:
            logger.info("SafeEventBridge attached to connection")
    
    def on_sdk_event(self, event: dict):
        """Called from SDK worker thread (sync)"""
        if not self._loop or not self._queue:
            # Buffer events until WebSocket connects
            if len(self._buffer) < self._buffer_max:
                self._buffer.append(event)
            else:
                # Buffer full, drop oldest events
                self._buffer.pop(0)
                self._buffer.append(event)
            return
        
        try:
            # Thread-safe push to queue
            self._loop.call_soon_threadsafe(self._queue.put_nowait, event)
        except asyncio.QueueFull:
            # Backpressure - send flood summary instead of dropping
            self._flood_count += 1
            if self._flood_count % 100 == 0:
                flood_event = {
                    "type": "event_flood_summary",
                    "dropped_count": self._flood_count,
                    "message": f"Event queue full, {self._flood_count} events summarized"
                }
                try:
                    # Try to push flood summary
                    self._loop.call_soon_threadsafe(self._queue.put_nowait, flood_event)
                except asyncio.QueueFull:
                    pass  # Can't even send flood summary
    
    async def consume(self) -> AsyncIterator[dict]:
        """Async iterator for consuming events"""
        if not self._queue:
            raise RuntimeError("Event bridge not attached")
        
        while True:
            try:
                event = await self._queue.get()
                yield event
            except asyncio.CancelledError:
                logger.info("Event consumption cancelled")
                break
            except Exception as e:
                logger.error(f"Error consuming event: {e}")
                break
