"""One way to hand work to a thread and its answer back to the GTK main loop.

``run_async(fn, on_ok, on_err, pool)`` runs ``fn()`` on ``pool`` and calls ``on_ok(result)`` or
``on_err(error)`` on the main loop. The callbacks are the only code that sees the answer, so
nothing touches GTK off the main thread. ``fn`` itself must not touch GTK.
"""
import concurrent.futures

from gi.repository import GLib


def pool(name, workers=1):
    """A named worker pool. Polls get a pool of their own, so a slow command never delays them."""
    return concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name)


def error_text(error):
    """What a failure says: its message, else the name of its type."""
    return str(error) or type(error).__name__


# The rule: whatever a thread hands to the main loop goes through ``call_on_main`` (``run_async`` does), so every
# answer has one priority and answers arrive in the order they were handed over (a cached value posted before the
# fresh one is never applied after it). Plain ``GLib.idle_add`` is for the main thread putting off its own work (a
# focus grab, a poll after this draw) and for decoration that may wait for a quiet loop (the living light's zones and level).
#
# Answers run before the window lays out and paints (GTK paints at GLib.PRIORITY_HIGH_IDLE + 20), not at the
# default idle priority after it. Where a frame takes longer to paint than the frame interval (a software renderer,
# a busy machine) a scene that moves is always due to paint again, and work at idle priority then never runs: the
# session's snapshot saying Moving picture off or reduced motion would not arrive to still that very scene.
ANSWER_PRIORITY = GLib.PRIORITY_HIGH_IDLE


def _deliver(callback, value):
    callback(value)
    return False        # an idle source runs once, whatever the callback returns


def call_on_main(callback, value):
    """Hand ``value`` from any thread (a subscription's, say) to ``callback`` on the main loop."""
    GLib.idle_add(_deliver, callback, value, priority=ANSWER_PRIORITY)


def run_async(fn, on_ok=None, on_err=None, pool=None):
    """Run ``fn()`` on ``pool``; then ``on_ok(result)`` or ``on_err(exception)`` on the main loop.

    A failure with no ``on_err`` is dropped. Returns the Future, or None when the pool is already
    shut down (the window closed), in which case neither callback runs."""
    def finished(future):
        if future.cancelled():
            return
        error = future.exception()
        if error is not None:
            if on_err is not None:
                call_on_main(on_err, error)
        elif on_ok is not None:
            call_on_main(on_ok, future.result())
    try:
        future = pool.submit(fn)
    except RuntimeError:        # cannot schedule new futures after shutdown
        return None
    future.add_done_callback(finished)
    return future
