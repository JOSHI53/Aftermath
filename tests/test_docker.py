"""Docker, against a stand-in engine on a real socket."""

import json
import os
import time
from unittest import mock

from . import fake_docker
from .support import HOME, Case, Session, write

from aftermath import docker, report


class Docker(Case):
    def test_a_container_with_its_image_and_volume(self):
        fake_docker.start(self)
        s = Session()
        found = s.run("docker run -d --name pg -p 5433:5432 postgres:17")
        self.assertEqual(sorted(found)[:2], ["added container pg", "added image postgres:17"])
        items = report.gather(s.store, "session-1")
        self.assertEqual([(i.label, i.title) for i in items], [("container", "pg"), ("image", "postgres:17")], "its unnamed volume isn't listed apart")
        self.assertEqual(items[0].detail, "postgres:17, running, :5433")
        self.assertEqual(items[0].size, 5000000)
        done, left = s.undo()
        self.assertEqual((sorted(done), left), (["added container pg", "added image postgres:17"], []))
        self.assertEqual([fake_docker.state()[k] for k in ("containers", "images", "volumes")], [[], [], []])

    def test_what_was_there_before_stays(self):
        fake_docker.start(self, images=[{"Id": "sha256:postgres:17", "RepoTags": ["postgres:17"], "Size": 1}],
                          volumes=[{"Name": "mydata", "CreatedAt": time.time() - 9999}])
        s = Session()
        s.run("docker run -d --name pg postgres:17")
        s.undo()
        self.assertEqual([i["RepoTags"] for i in fake_docker.state()["images"]], [["postgres:17"]])
        self.assertEqual([v["Name"] for v in fake_docker.state()["volumes"]], ["mydata"])

    def test_an_image_another_container_uses(self):
        fake_docker.start(self)
        s = Session()
        s.run("docker run -d --name pg postgres:17")
        os.system("docker run -d --name mine postgres:17")
        done, left = s.undo()
        self.assertEqual(done, ["added container pg"])
        self.assertIn("being used by a container", left[0][1])

    def test_a_volume_warns_about_its_data(self):
        from aftermath import undo

        fake_docker.start(self)
        s = Session()
        s.run("docker volume create data")
        plan = undo.plan(s.store.changes()[0])
        self.assertEqual(([x.text for x in plan.steps], plan.warning), (["docker volume rm data"], "deletes the data in this volume for good"))

    def test_docker_stopping_is_not_a_removal(self):
        fake_docker.start(self)
        s = Session()
        s.run("docker volume create data")
        os.environ["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"
        self.assertEqual(s.run("true x"), ["added volume data"])
        done, left = s.undo()
        self.assertEqual((done, left[0][1]), ([], "Docker isn't running"))

    def test_docker_starting_later(self):
        s = Session()
        fake_docker.start(self, volumes=[{"Name": "old", "CreatedAt": time.time() - 9999}])
        self.assertEqual(s.run("docker volume create data"), ["added volume data"])


class SomeoneElses(Case):
    """You use Docker in another window while Claude works."""

    def meanwhile(self, session, command, mine):
        """My own command runs while Claude's does."""
        call = session.before(command)
        os.system(mine)
        session.after(call, command)
        return session.changes()

    def setUp(self):
        super().setUp()
        fake_docker.start(self, images=[{"Id": "sha256:postgres:17", "RepoTags": ["postgres:17"], "Size": 1}])
        os.system("docker run -d --name old postgres:17; docker volume create kept")
        self.session = Session()

    def test_a_command_that_could_not_have_done_it(self):
        for command in ("npm install", "git commit -am x && git log", "npm i -g cowsay", "sleep 5; ls"):
            self.assertEqual(self.meanwhile(self.session, command, "docker run -d --name mine postgres:17"), [], command)
            self.assertEqual(self.meanwhile(self.session, command, "docker rm -f mine"), [], command)

    def test_a_container_that_ends_is_no_loss(self):
        self.assertEqual(self.meanwhile(self.session, "npm test", "docker rm -f old"), [])
        self.assertEqual(self.session.run("docker volume rm kept"), ["removed volume kept"])

    def test_a_script_might_have(self):
        from aftermath import undo

        self.meanwhile(self.session, "./setup.sh", "docker run -d --name mine postgres:17")
        self.session.run("npm i -g cowsay")
        self.assertEqual(self.session.changes(), ["added container mine (inferred)", "added npm cowsay"])
        # `all` leaves it for me to decide, and says so
        aside = []
        chosen = undo.choose(self.session.store, ["all"], "session-1", aside)
        plans = undo.plan_all(self.session.store, chosen, aside)
        self.assertEqual([(p.change.kind, p.possible) for p in plans], [("npm", True), ("container", False)])
        self.assertEqual((plans[1].reason, plans[1].manual), ("only its timing ties it to Claude", "If it isn't yours: aftermath undo 1"))
        self.assertEqual(self.session.undo(), (["added npm cowsay"], []))
        with self.assertRaisesRegex(undo.UndoFailed, "undo by number what isn't yours: #1 container mine"):
            undo.choose(self.session.store, ["all"], "session-1")
        # by number it goes, with a warning
        plan = undo.plan_all(self.session.store, undo.choose(self.session.store, ["1"], "session-1"))[0]
        self.assertEqual(plan.warning, "may be yours (only its timing ties it to Claude) and deletes anything stored inside the container")
        self.assertEqual(self.session.undo("1"), (["added container mine (inferred)"], []))

    def test_naming_it_or_docker_is_reason_enough(self):
        self.assertEqual(self.meanwhile(self.session, "supabase start", "docker run -d --name db postgres:17"), ["added container db"])


class FindingTheSocket(Case):
    def test_the_chosen_context(self):
        """Docker Desktop, Colima and OrbStack each add a context with a socket of its own."""
        for name in ("colima", "other"):
            write("~/.%s.sock" % name)
            write("~/.docker/contexts/meta/hash-of-%s/meta.json" % name,
                  json.dumps({"Name": name, "Endpoints": {"docker": {"Host": "unix://%s/.%s.sock" % (HOME, name)}}}))
        write("~/.docker/config.json", '{"currentContext": "colima"}')
        with mock.patch.dict(os.environ):
            del os.environ["DOCKER_HOST"]
            self.assertEqual(docker.socket_path(), HOME + "/.colima.sock")
            os.environ["DOCKER_CONTEXT"] = "other"
            self.assertEqual(docker.socket_path(), HOME + "/.other.sock")
            os.environ["DOCKER_CONTEXT"] = "missing"
            self.assertNotIn(HOME, docker.socket_path() or "")


class Answers(Case):
    def test_chunked_and_line_by_line_answers(self):
        self.assertEqual(docker._dechunk(b"4\r\nwiki\r\n5;x=1\r\npedia\r\n0\r\n\r\n"), b"wikipedia")

    def test_times(self):
        self.assertEqual(docker._seconds("2026-01-01T00:00:00Z"), 1767225600.0)
        self.assertEqual(docker._seconds("2026-01-01T02:00:00.123+02:00"), 1767225600.0)
        self.assertIsNone(docker._seconds("soon"))
