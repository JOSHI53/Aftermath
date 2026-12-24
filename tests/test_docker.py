"""Docker, against a stand-in engine on a real socket."""

import os
import time

from . import fake_docker
from .support import Case, Session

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


class Answers(Case):
    def test_chunked_and_line_by_line_answers(self):
        self.assertEqual(docker._dechunk(b"4\r\nwiki\r\n5;x=1\r\npedia\r\n0\r\n\r\n"), b"wikipedia")

    def test_times(self):
        self.assertEqual(docker._seconds("2026-01-01T00:00:00Z"), 1767225600.0)
        self.assertEqual(docker._seconds("2026-01-01T02:00:00.123+02:00"), 1767225600.0)
        self.assertIsNone(docker._seconds("soon"))
