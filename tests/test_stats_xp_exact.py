"""Exact level conversion, independent integer oracle; no Discord or database."""
import ast
from pathlib import Path
import random
import statistics
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]
NAMES={'xp_required_for_level','_xp_before_level','calculate_level_from_total_xp','total_xp_for'}

def extract(path):
    tree=ast.parse(path.read_text())
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in NAMES]
    env={}
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),env)
    return env

def old_req(n):
    n=max(0,int(n))
    return 5*n*n+50*n+100

def old_convert(x):
    x=max(0,int(x));level=0
    while x>=old_req(level):
        x-=old_req(level);level+=1
    return level,x,old_req(level)

def old_total(n,x):
    return sum(old_req(i) for i in range(max(0,int(n))))+max(0,int(x))

class XPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env=extract(ROOT/'utils/stats_service.py')
        cls.convert=staticmethod(env['calculate_level_from_total_xp'])
        cls.total=staticmethod(env['total_xp_for'])
        cls.req=staticmethod(env['xp_required_for_level'])

    def test_base_and_negative(self):
        for x in (-1000,-1,0,1,99,100,101):
            self.assertEqual(self.convert(x),old_convert(x))
        for n,x in ((-5,-5),(-2,3),(0,-3),(0,99),(1,100)):
            self.assertEqual(self.total(n,x),old_total(n,x))

    def test_every_boundary(self):
        running=0
        for n in range(1001):
            self.assertEqual(self.total(n,0),running)
            self.assertEqual(self.convert(running),(n,0,old_req(n)))
            self.assertEqual(self.convert(running+old_req(n)-1),(n,old_req(n)-1,old_req(n)))
            if n: self.assertEqual(self.convert(running-1),(n-1,old_req(n-1)-1,old_req(n-1)))
            running+=old_req(n)

    def test_random_import_values(self):
        rng=random.Random(18)
        for _ in range(300):
            x=rng.randrange(1_000_000_001)
            self.assertEqual(self.convert(x),old_convert(x))

    def test_total_roundtrip(self):
        rng=random.Random(42)
        for _ in range(300):
            lvl=rng.randrange(1001); remainder=rng.randrange(old_req(lvl))
            self.assertEqual(self.total(lvl,remainder),old_total(lvl,remainder))
            self.assertEqual(self.convert(self.total(lvl,remainder)),(lvl,remainder,old_req(lvl)))

    def test_oversized_current_xp_not_clamped(self):
        for n,x in ((1,1000),(200,1000000000),(0,9999)):
            self.assertEqual(self.total(n,x),old_total(n,x))

    def test_input_coercion(self):
        for v in ('100',104.9,False,True,-10.5):
            self.assertEqual(self.convert(v),old_convert(v))
            self.assertEqual(self.total(v,v),old_total(v,v))
        for v in ('bad',None,float('inf')):
            with self.assertRaises((TypeError,ValueError,OverflowError)): self.convert(v)
            with self.assertRaises((TypeError,ValueError,OverflowError)): self.total(v,0)

    def test_int64_max(self):
        x=2**63-1
        lvl,rem,needed=self.convert(x)
        self.assertGreaterEqual(rem,0)
        self.assertLess(rem,needed)
        self.assertEqual(needed,old_req(lvl))
        self.assertEqual(self.total(lvl,rem),x)
        self.assertEqual(self.total(lvl+1,0)-self.total(lvl,0),needed)
        self.assertEqual(self.convert(self.total(lvl,0)),(lvl,0,needed))

    def test_large_exact_edges(self):
        n=10**8
        start=self.total(n,0)
        self.assertEqual(self.convert(start),(n,0,old_req(n)))
        self.assertEqual(self.convert(start-1),(n-1,old_req(n-1)-1,old_req(n-1)))
        self.assertEqual(self.total(n+1,0)-start,old_req(n))


def benchmark():
    ref=extract(ROOT/'reference/utils/stats_service.py');candidate=extract(ROOT/'utils/stats_service.py')
    rng=random.Random(49)
    cases=[('small', [rng.randrange(40000) for _ in range(1000)]),('import', [rng.randrange(1_000_000_001) for _ in range(1000)])]
    for name,values in cases:
        times=[[],[]]
        for turn in range(5):
            outputs={}
            for k in (turn%2,1-turn%2):
                funcs=(ref,candidate)[k];start=time.perf_counter()
                rows=[funcs['calculate_level_from_total_xp'](v) for v in values]
                recomposed=[funcs['total_xp_for'](a,b) for a,b,c in rows]
                times[k].append((time.perf_counter()-start)*1000)
                outputs[k]=(rows,recomposed)
            assert outputs[0]==outputs[1] and outputs[0][1]==values
        print(name,1000,'convert+total median ms',*[round(statistics.median(ts),3) for ts in times],flush=True)

if __name__=='__main__': benchmark()
