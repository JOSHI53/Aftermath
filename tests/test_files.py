"""Keeping copies of files and putting them back without losing anyone's work."""

import os
import random
import shutil
import stat

from .support import HOME, PROJECT, STATE, Case, read, write

from aftermath import files, paths


def lines(text):
    return text.splitlines(keepends=True)


class Merge(Case):
    base = "a\nb\nc\nd\ne\n"

    def merged(self, ours, theirs, base=None):
        found = files.merge3(lines(base or self.base), lines(ours), lines(theirs))
        return None if found is None else "".join(found)

    def test_edits_in_different_places(self):
        self.assertEqual(self.merged("A\nb\nc\nd\ne\n", "a\nb\nc\nd\nE\n"), "A\nb\nc\nd\nE\n")

    def test_same_place_is_a_conflict(self):
        self.assertIsNone(self.merged("a\nX\nc\nd\ne\n", "a\nY\nc\nd\ne\n"))
        self.assertIsNone(self.merged("a\nnew1\nb\nc\nd\ne\n", "a\nnew2\nb\nc\nd\ne\n"))

    def test_same_edit_twice_is_fine(self):
        self.assertEqual(self.merged("a\nX\nc\nd\ne\n", "a\nX\nc\nd\ne\n"), "a\nX\nc\nd\ne\n")

    def test_random_edits_never_lose_a_line(self):
        """Taking Claude's added lines out must leave every other line alone."""
        chance = random.Random(7)
        for _ in range(400):
            before = ["old %d\n" % n for n in range(chance.randrange(0, 12))]
            after = list(before)
            for n in range(chance.randrange(1, 4)):
                after.insert(chance.randrange(len(after) + 1), "claude %d\n" % n)
            current = list(after)
            for n in range(chance.randrange(0, 4)):
                current.insert(chance.randrange(len(current) + 1), "mine %d\n" % n)
            result = files.undone_content("".join(before).encode(), "".join(after).encode(), "".join(current).encode())
            if result is not None:
                expected = [l for l in current if not l.startswith("claude")]
                self.assertEqual(result.decode(), "".join(expected))


class Restoring(Case):
    path = HOME + "/.zshrc"

    def change(self, before, after):
        """Record a file before and after an edit, as a hook would."""
        old = new = None
        if before is not None:
            write(self.path, before)
            old = files.describe(self.path)
        if after is None:
            os.unlink(self.path)
        else:
            write(self.path, after)
            new = files.describe(self.path)
        return old, new

    def undo(self, old, new):
        step, detail = files.plan_restore(self.path, old, new)
        return step, files.restore(self.path, old, step, detail, "test")

    def test_an_edit(self):
        states = self.change("one\n", "one\ntwo\n")
        self.assertEqual(self.undo(*states)[0], "write")
        self.assertEqual(read(self.path), "one\n")
        self.assertEqual(read(STATE + "/trash/test/.zshrc"), "one\ntwo\n")

    def test_an_edit_followed_by_my_own(self):
        states = self.change("one\n", "one\ntwo\n")
        write(self.path, "mine\none\ntwo\n")
        self.assertEqual(self.undo(*states)[0], "merge")
        self.assertEqual(read(self.path), "mine\none\n")

    def test_my_edit_in_the_same_place_wins(self):
        states = self.change("one\n", "two\n")
        write(self.path, "three\n")
        with self.assertRaises(files.Conflict):
            self.undo(*states)
        self.assertEqual(read(self.path), "three\n")

    def test_a_new_file_goes_to_the_trash(self):
        states = self.change(None, "new\n")
        self.undo(*states)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(read(STATE + "/trash/test/.zshrc"), "new\n")

    def test_a_new_file_i_edited_stays(self):
        states = self.change(None, "new\n")
        write(self.path, "new\nmine\n")
        with self.assertRaises(files.Conflict):
            self.undo(*states)
        self.assertTrue(os.path.exists(self.path))

    def test_a_deleted_file_comes_back(self):
        write(self.path, "one\n")
        os.chmod(self.path, 0o600)
        old = files.describe(self.path)
        os.unlink(self.path)
        self.undo(old, None)
        self.assertEqual((read(self.path), stat.S_IMODE(os.stat(self.path).st_mode)), ("one\n", 0o600))

    def test_a_deleted_file_i_replaced_stays(self):
        old, _ = self.change("one\n", None)
        write(self.path, "mine\n")
        with self.assertRaises(files.Conflict):
            self.undo(old, None)
        self.assertEqual(read(self.path), "mine\n")

    def test_permissions_come_back(self):
        write(self.path, "one\n")
        os.chmod(self.path, 0o600)
        old = files.describe(self.path)
        os.chmod(self.path, 0o777)
        self.undo(old, files.describe(self.path))
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_writing_through_a_link_keeps_the_link(self):
        """Dotfiles are often links into a dotfiles folder."""
        real = write(HOME + "/dotfiles/zshrc", "one\n")
        os.symlink(real, self.path)
        old = files.describe(self.path)
        write(self.path, "one\ntwo\n")
        self.undo(old, files.describe(self.path))
        self.assertTrue(os.path.islink(self.path))
        self.assertEqual(read(real), "one\n")

    def test_a_link_replaced_by_a_file_becomes_a_link_again(self):
        real = write(HOME + "/dotfiles/zshrc", "one\n")
        os.symlink(real, self.path)
        old = files.describe(self.path)
        os.unlink(self.path)
        write(self.path, "flat\n")
        self.undo(old, files.describe(self.path))
        self.assertEqual(os.readlink(self.path), real)

    def test_binary_files(self):
        with open(self.path, "wb") as handle:
            handle.write(b"\0\xff\xfe1")
        old = files.describe(self.path)
        with open(self.path, "wb") as handle:
            handle.write(b"\0\xff\xfe2")
        new = files.describe(self.path)
        self.assertEqual(self.undo(old, new)[0], "write")
        with open(self.path, "rb") as handle:
            self.assertEqual(handle.read(), b"\0\xff\xfe1")

    def test_a_missing_copy_is_admitted(self):
        old, new = self.change("one\n", "two\n")
        os.unlink(files._blob_path(old["blob"]))
        with self.assertRaisesRegex(files.Conflict, "no copy"):
            self.undo(old, new)

    def test_a_damaged_copy_is_not_used(self):
        old, new = self.change("one\n", "two\n")
        with open(files._blob_path(old["blob"]), "w") as handle:
            handle.write("garbage")
        with self.assertRaisesRegex(files.Conflict, "no copy"):
            self.undo(old, new)
        self.assertEqual(read(self.path), "two\n")


class Capturing(Case):
    def test_a_folder_about_to_be_deleted(self):
        write(HOME + "/work/a/b.txt", "deep\n")
        write(HOME + "/work/run.sh", "x\n")
        os.chmod(HOME + "/work/run.sh", 0o755)
        os.symlink("run.sh", HOME + "/work/link")
        found = files.capture([(HOME + "/work", "delete")], PROJECT, "call-1")
        tree = found[HOME + "/work"]["tree"]
        shutil.rmtree(HOME + "/work")
        step, detail = files.plan_restore(HOME + "/work", found[HOME + "/work"]["meta"], None)
        files.restore(HOME + "/work", found[HOME + "/work"]["meta"], step, detail, "test", tree)
        self.assertEqual(read(HOME + "/work/a/b.txt"), "deep\n")
        self.assertTrue(os.access(HOME + "/work/run.sh", os.X_OK))
        self.assertEqual(os.readlink(HOME + "/work/link"), "run.sh")

    def test_a_new_nested_folder_is_one_entry(self):
        found = files.capture([(HOME + "/a/b/c", "write")], PROJECT, "call-1")
        self.assertEqual(found, {HOME + "/a": {"meta": None}})

    def test_project_files_are_left_alone(self):
        self.assertEqual(files.capture([(PROJECT + "/x", "write"), ("/tmp/x", "write")], PROJECT, "call-1"), {})

    def test_large_files_are_noted_but_not_copied(self):
        write(HOME + "/big.bin", "x" * (3 << 20))
        meta = files.capture([(HOME + "/big.bin", "write")], PROJECT, "c")[HOME + "/big.bin"]["meta"]
        self.assertEqual((meta["size"], meta.get("blob")), (3 << 20, None))

    def test_copies_can_be_turned_off(self):
        paths._config = dict(paths.DEFAULTS, backup=False)
        write(HOME + "/x", "1")
        meta = files.capture([(HOME + "/x", "write")], PROJECT, "c")[HOME + "/x"]["meta"]
        self.assertNotIn("blob", meta)

    def test_copies_are_private(self):
        write(HOME + "/.npmrc", "token")
        meta = files.describe(HOME + "/.npmrc")
        blob = files._blob_path(meta["blob"])
        self.assertEqual(stat.S_IMODE(os.stat(blob).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(paths.BLOB_DIR).st_mode), 0o700)


class Showing(Case):
    def test_credential_files_are_never_shown(self):
        write(HOME + "/.npmrc", "a\n")
        old = files.describe(HOME + "/.npmrc")
        write(HOME + "/.npmrc", "b\n")
        self.assertIsNone(files.diff_text(HOME + "/.npmrc", old, files.describe(HOME + "/.npmrc")))

    def test_secrets_are_masked_in_other_files(self):
        write(HOME + "/.zshrc", "a\n")
        old = files.describe(HOME + "/.zshrc")
        write(HOME + "/.zshrc", "a\nexport OPENAI_API_KEY=verysecretvalue\n")
        text = files.diff_text(HOME + "/.zshrc", old, files.describe(HOME + "/.zshrc"))
        self.assertIn("+export OPENAI_API_KEY=***", text)
        self.assertEqual(files.diff_counts(old, files.describe(HOME + "/.zshrc")), (1, 0))
