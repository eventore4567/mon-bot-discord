"""Equivalence of the ordinary Fun cooldown cache using synthetic monotonic time."""
import ast
from collections import OrderedDict
from pathlib import Path
import random
import statistics
import time
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def extract(path):
    tree = ast.parse(path.read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'FunSocial')
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in ('__init__', '_throttle')]
    assert len(methods) == 2
    for method in methods:
        for arg in method.args.args:
            arg.annotation = None
        method.returns = None
    unit = ast.Module(body=[ast.ClassDef(name='Subject', bases=[], keywords=[], body=methods, decorator_list=[])], type_ignores=[])
    clock = SimpleNamespace(now=100.)
    env = {'time': SimpleNamespace(monotonic=lambda: clock.now), 'OrderedDict': OrderedDict}
    exec(compile(ast.fix_missing_locations(unit), str(path), 'exec'), env)
    return env['Subject'](None), clock


def reference_model():
    # Independent, simple filtering oracle: same public contract, no SDK.
    clock = SimpleNamespace(now=100.)
    class Model:
        def __init__(self):
            self.last_action = {}
        def _throttle(self, guild_id, user_id):
            key = (guild_id, user_id)
            now = clock.now
            if now - self.last_action.get(key, 0.) < 4:
                return True
            self.last_action[key] = now
            if len(self.last_action) > 5000:
                self.last_action = {key: t for key, t in self.last_action.items() if now - t < 180}
            return False
    return Model(), clock


def make_pair(*, exact_reference=False):
    ref = extract(ROOT/'reference/cogs/fun_social.py') if exact_reference else reference_model()
    return ref, extract(ROOT/'cogs/fun_social.py')


class CacheTests(unittest.TestCase):
    def compare(self, events, checkpoint_every=100):
        (ref, a), (candidate, b) = make_pair()
        for i, (now, guild, user) in enumerate(events):
            a.now = b.now = now
            self.assertEqual(ref._throttle(guild, user), candidate._throttle(guild, user), (i, now, guild, user))
            if i % checkpoint_every == 0:
                self.assertEqual(dict(ref.last_action), dict(candidate.last_action))
        self.assertEqual(dict(ref.last_action), dict(candidate.last_action))
        return ref, candidate

    def test_cooldown_boundary(self):
        self.compare([(100,1,1),(103.999,1,1),(104,1,1),(104,1,1),(108,1,1)],1)

    def test_guild_separation(self):
        self.compare([(100,1,1),(100,2,1),(100,1,2),(101,1,1),(104,1,1)],1)

    def test_initial_clock_preserved(self):
        self.compare([(0,1,1),(3,1,1),(4,1,1),(8,1,1)],1)

    def test_threshold_exact(self):
        events = [(100, 1, i) for i in range(5000)]
        ref, candidate = self.compare(events)
        self.assertEqual(len(candidate.last_action),5000)
        ref, candidate = self.compare(events+[(280, 1, 5001)])
        self.assertEqual(len(candidate.last_action),1)

    def test_expiration_boundary(self):
        events = [(100,1,i) for i in range(5000)]
        events += [(279.999,1,5000)]
        ref, candidate = self.compare(events)
        self.assertEqual(len(candidate.last_action),5001)
        events += [(280,1,5001)]
        ref, candidate = self.compare(events)
        self.assertEqual(len(candidate.last_action),2)

    def test_refreshed_old_key_not_expired(self):
        events = [(100,1,i) for i in range(5000)]
        events += [(104,1,0),(280,1,5001)]
        ref, candidate = self.compare(events)
        self.assertEqual(dict(candidate.last_action),{(1,0):104,(1,5001):280})

    def test_equal_timestamps(self):
        events = [(100,1,i) for i in range(5200)]
        ref, candidate = self.compare(events+[(280,1,5201)])
        self.assertEqual(len(candidate.last_action),1)

    def test_bulk_expiration_releases_mapping(self):
        candidate, clock = extract(ROOT/'cogs/fun_social.py')
        for i in range(5500):
            clock.now = 100
            candidate._throttle(1,i)
        previous = candidate.last_action
        clock.now = 280
        candidate._throttle(1,5600)
        self.assertEqual(dict(candidate.last_action),{(1,5600):280})
        self.assertIsNot(candidate.last_action,previous)

    def test_small_expiration_does_not_rebuild_mapping(self):
        candidate, clock = extract(ROOT/'cogs/fun_social.py')
        for i in range(5001):
            clock.now = 100 if i==0 else 101
            candidate._throttle(1,i)
        previous = candidate.last_action
        clock.now = 280
        candidate._throttle(1,5600)
        self.assertEqual(len(candidate.last_action),5001)
        self.assertNotIn((1,0),candidate.last_action)
        self.assertIs(candidate.last_action,previous)

    def test_random_ordinary_sequence(self):
        rng = random.Random(42)
        events = []
        now = 100
        for i in range(9000):
            now += rng.random()*0.025
            events.append((now,rng.randrange(10),rng.randrange(1000)))
        self.compare(events)


def benchmark():
    events = [(100+i*0.01,1+i%8,i) for i in range(6500)]
    events += [(170+i*0.01,1+i%8,i) for i in range(3000)]
    times = [[],[]]
    for _ in range(5):
        pair = make_pair(exact_reference=True)
        for j,(subject,clock) in enumerate(pair):
            start = time.perf_counter()
            for now,guild,user in events:
                clock.now = now
                subject._throttle(guild,user)
            times[j].append((time.perf_counter()-start)*1000)
        assert dict(pair[0][0].last_action)==dict(pair[1][0].last_action)
    for name, t in zip(('reference','candidate'),times):
        print(name, 'ms', [round(v,3) for v in t], 'median',round(statistics.median(t),3))


if __name__ == '__main__':
    benchmark()
