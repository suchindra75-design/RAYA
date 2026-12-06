import asyncio
import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class QuickCloseTests(unittest.TestCase):
    def test_slow_close_does_not_block(self):
        import main

        closed = []

        class SlowCM:
            async def __aenter__(self):
                return "session"

            async def __aexit__(self, *exc):
                await asyncio.sleep(3)
                closed.append(True)

        async def run():
            bg: set = set()
            t0 = time.monotonic()
            async with main._QuickClose(SlowCM(), bg) as s:
                self.assertEqual(s, "session")
            took = time.monotonic() - t0
            self.assertLess(took, 2.0)
            self.assertEqual(len(bg), 1, "the close goes on in the background")
            await asyncio.sleep(3.2)
            self.assertEqual(closed, [True])
            self.assertEqual(len(bg), 0)

        asyncio.run(run())

    def test_a_shut_down_worker_pool_is_logged_and_replaced(self):
        import contextlib
        import io
        import main

        async def run():
            loop = asyncio.get_running_loop()
            main._install_worker_pool(loop)
            self.assertEqual(await loop.run_in_executor(None, lambda: 2 + 2), 4)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                loop._default_executor.shutdown(wait=False)     # what some code did to Raya
            self.assertIn("worker pool is being shut down by", out.getvalue())
            with self.assertRaises(RuntimeError):
                await loop.run_in_executor(None, lambda: 1)
            main._install_worker_pool(loop)                       # Raya's recovery
            self.assertEqual(await loop.run_in_executor(None, lambda: 3), 3)

        asyncio.run(run())

    def test_error_text_reads_inside_task_groups(self):
        import main
        e = BaseExceptionGroup("unhandled errors in a TaskGroup", [ValueError("1007 Request contains an invalid argument")])
        self.assertIn("1007", main._error_text(e))
        self.assertIn("ValueError", main._error_text(e))


if __name__ == "__main__":
    unittest.main()
