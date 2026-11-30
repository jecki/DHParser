#!/usr/bin/env python3


import sys, os

from examples.re.reParser import serialize_re

scriptpath = os.path.dirname(__file__) or '.'
sys.path.append(os.path.abspath(os.path.join(scriptpath, '..')))
scriptpath = os.path.abspath(scriptpath)

from DHParser.configuration import set_config_value, read_local_config
from DHParser.nodetree import Node
from reParser import compile_src, chRanges, serialize_re, flagProcessing
from runeranges import RRstr, sort_and_merge, range_intersection

# read_local_config(os.path.join(scriptpath, 'reConfig.ini'))

class TestFlagProcessing:
    def setup_class(self):
        set_config_value('re.KeepFixedCharSets', True, allow_new_key=True)

    def test_flags_processing(self):
        result, errors = compile_src('\ufeff' + r'\s(?u:\w(?a:\w(?u:\w)(?a:\w)))', 'AST')
        assert not errors
        fp = flagProcessing.factory()
        result = fp(result)
        print(result.as_sxpr())


class TestChRanages:
    def test_ch_ranges(self):
        rr = [RRstr("2-5"), RRstr("B-E"), RRstr("H-K"), RRstr("b-e"), RRstr("h-p")]
        sort_and_merge(rr)
        assert serialize_re(Node('charset', chRanges(rr))) == "[2-5B-EH-Kb-eh-p]"

        rr = [RRstr("b-e"), RRstr("2-5"), RRstr("B-E"), RRstr("C-K"), RRstr("f-p")]
        sort_and_merge(rr)
        assert serialize_re(Node('charset', chRanges(rr))) == "[2-5B-Kb-p]"

        rrA = (RRstr("0-4"), RRstr("F-H"), RRstr("a-c"))
        rrB = (RRstr("2-7"), RRstr("B-G"), RRstr("b-b"))
        rrC = range_intersection(rrA, rrB)
        assert serialize_re(Node('charset', chRanges(rrC))) == "[2-4F-Gb]"


class TestNormalizer:
    def setup_class(self):
        set_config_value('re.KeepFixedCharSets', True, allow_new_key=True)

    def check(self, re_src, expected):
        result, errors = compile_src('\ufeff' + re_src, 'normalized')
        assert not errors
        serialized = serialize_re(result)
        if expected is not None:
            assert serialized == expected
        else:
            print(result.as_sxpr())
            print(serialized)  # for test-debugging or just trying things

    def test_basic(self):
        self.check(r'[A-Z]|[a-z]|[0-9]', '[0-9A-Za-z]')
        self.check(r'[\U00010000-\U0010FFFF]', r'[\U010000-\U10ffff]')

    # def test_charsets(self):
    #     self.check(r'[^a\d\S]', None)
    #     self.check(r'(?a)[^a\d\S]', None)
    #     pass

    def test_normalizer(self):
        self.check(r'(?a)[^a\d\S]', r'[[^a]&&\D&&\s]')
        self.check(r'(?a)[a\d\S]', r'[a]|\d|\S')




if __name__ == "__main__":
    from DHParser.testing import runner
    runner("", globals())