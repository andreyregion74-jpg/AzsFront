import os
import tempfile
import unittest
from pathlib import Path

from azsfront.singleton import InstanceLock, mutex_name


@unittest.skipUnless(os.name == "nt", "именованный мьютекс Windows")
class InstanceLockTest(unittest.TestCase):
    def test_second_copy_is_refused_until_first_releases(self):
        with tempfile.TemporaryDirectory() as d:
            first, second = InstanceLock(Path(d)), InstanceLock(Path(d))
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_different_folders_do_not_conflict(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            one, two = InstanceLock(Path(a)), InstanceLock(Path(b))
            self.assertTrue(one.acquire())
            self.assertTrue(two.acquire())
            one.release()
            two.release()

    def test_name_is_stable_and_per_folder(self):
        self.assertEqual(mutex_name(Path(".")), mutex_name(Path(".").resolve()))
        self.assertNotEqual(mutex_name(Path(tempfile.gettempdir())), mutex_name(Path(".")))


if __name__ == "__main__":
    unittest.main()
