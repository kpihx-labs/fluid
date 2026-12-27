import asyncio
from contextlib import contextmanager


class CommandBus:
    """Fan out committed commands on the app loop. SQLite holds the durable queue."""

    def __init__(self):
        self._subscribers = {}

    @contextmanager
    def subscribe(self, device_id):
        queue = asyncio.Queue(maxsize=128)
        subscribers = self._subscribers.setdefault(device_id, set())
        subscribers.add(queue)
        try:
            yield queue
        finally:
            subscribers.remove(queue)
            if not subscribers:
                del self._subscribers[device_id]

    def is_connected(self, device_id):
        return device_id in self._subscribers

    def publish(self, device_id, command):
        for queue in self._subscribers.get(device_id, ()):
            if queue.full():
                # Close a slow stream so it can recover pending commands from SQLite.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(command)
