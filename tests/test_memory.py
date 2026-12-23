"""memory.py: before a model loads, only what is in the way is unloaded: the smallest one that alone makes room, else
the least recently used first; a model in use
is left alone unless the caller may wait; a model whose lock the caller holds is stopped directly."""
import threading
import unittest

from kakapo import memory


class Fake:
    def __init__(self, name, gb, used, loaded=True):
        self.name, self.gb, self.used, self.is_loaded, self.lock = name, gb, used, loaded, threading.Lock()

    def stop(self):
        self.is_loaded = False

    def register(self):
        memory.register(self.name, lambda: self.is_loaded, lambda: self.gb, self.stop, lock=self.lock, last_used=lambda: self.used)
        return self


class MakeRoomTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(memory._RESIDENTS)
        memory._RESIDENTS.clear()
        self.log = []

    def tearDown(self):
        memory._RESIDENTS.clear()
        memory._RESIDENTS.update(self._saved)

    def room(self, name, gb, **kw):
        return memory.make_room(name, gb, budget=33.6, log=self.log.append, **kw)

    def test_nothing_is_unloaded_when_the_new_model_fits(self):
        Fake("llm", 7, 1).register()
        Fake("editor", 10, 2).register()
        self.assertEqual(self.room("speech", 8), [])  # VoxCPM2 next to the 9B chat model and the editor: 25 GB
        self.assertEqual(self.log, [])

    def test_the_least_recently_used_go_first_and_only_until_it_fits(self):
        llm = Fake("llm", 20, used=1).register()
        editor = Fake("editor", 10, used=2).register()
        self.assertEqual(self.room("speech", 29), ["llm", "editor"])  # Drama 3: 59 GB -> 39 -> 29
        self.assertFalse(llm.is_loaded or editor.is_loaded)
        self.assertIn("unloaded llm, editor", self.log[-1])
        # the editor (10 GB) next to Drama 3 (29) and the 4B chat model (4): 43 GB; neither but Drama 3 alone makes
        # room, so it goes and the 4B stays, although it was used less recently
        small = Fake("llm", 4, used=3).register()
        Fake("speech", 29, used=4).register()
        self.assertEqual(self.room("editor", 10), ["speech"])
        self.assertTrue(small.is_loaded)

    def test_the_smallest_model_that_makes_room_goes_rather_than_the_oldest(self):
        # a book chapter: Drama 3 (27 GB) made the last line, the line judge (3) heard it, the director (4.7) loads
        drama = Fake("speech", 27, used=1).register()
        judge = Fake("judge", 3, used=2).register()
        self.assertEqual(self.room("llm", 4.7), ["judge"])  # 34.7 GB: the judge alone makes room
        self.assertTrue(drama.is_loaded)
        self.assertFalse(judge.is_loaded)

    def test_a_model_in_use_is_left_alone_unless_the_caller_may_wait(self):
        busy = Fake("speech", 29, used=1).register()
        busy.lock.acquire()
        try:
            self.assertEqual(self.room("llm", 20), [])
            self.assertTrue(busy.is_loaded)
            self.assertIn("in use", self.log[-1])
        finally:
            busy.lock.release()
        busy.lock.acquire()
        threading.Timer(0.2, busy.lock.release).start()  # the line being made finishes
        self.assertEqual(self.room("llm", 20, wait=True), ["speech"])  # waits for it, then unloads

    def test_a_model_whose_lock_the_caller_holds_is_stopped_directly(self):
        speech = Fake("speech", 29, used=1).register()
        with speech.lock:  # an edit holds the speech model's lock while the editor starts
            self.assertEqual(self.room("editor", 10, held=("speech",)), ["speech"])
        self.assertFalse(speech.is_loaded)

    def test_sizes_come_from_the_models_catalogue(self):
        self.assertGreater(memory.need_of("dots-edit"), 0)
        self.assertEqual(memory.need_of("no-such-model", default=5.0), 5.0)


if __name__ == "__main__":
    unittest.main()
