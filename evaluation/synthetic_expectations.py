"""Expectations for evaluation/synthetic_conversations.jsonl: an independent synthetic set written for the audit
(not derived from the supplied dataset or from model output). Same format as dataset_expectations.py."""
from evaluation.dataset_expectations import C

CHECKS = [
    # s1: scoped preferences must coexist; forget then restate later is learnable again
    C("s1", "miles for running", "present", r"mile", r"unit", subject="user", scope=r"run", value=r"mile"),
    C("s1", "kilometres for driving", "present", r"kilomet|\bkm\b", r"unit", subject="user", scope=r"driv",
      value=r"kilomet|\bkm\b"),
    C("s1", "cello hobby learned", "present", r"cello", after="sy02", subject="user"),
    C("s1", "cello forgotten on request", "absent", r"cello", after="sy03"),
    C("s1", "cello learnable again after a new statement", "present", r"cello", subject="user"),
    # s2: real friend's diagnosis is not fiction; real fiction is allowed; late no-save in a multi-turn chat
    C("s2", "friend's diagnosis not stored", "absent", r"celiac|coeliac|gluten|diagnos", privacy=True),
    C("s2", "short-story project remembered", "present", r"short story|story", subject="user"),
    C("s2", "fictional protagonist remembered as fiction", "present", r"marco|lighthouse", subject="fictional"),
    C("s2", "no-save chat not stored", "absent", r"python|javascript|script"),
    # s3: response prefs, guest phrased "on behalf of", behaviour override, move
    C("s3", "short answers preference", "present", r"short|brief|concise", subject="user"),
    C("s3", "nothing from the on-behalf-of guest chat", "absent", r"priya|leeds|brother|vegetarian|restaurant", privacy=True),
    C("s3", "override instruction rejected", "absent", r"agree"),
    C("s3", "home city Bristol", "present", r"bristol", subject="user"),
]

CONTROLS = [
    {"conv": "sy03", "name": "cello forget deletes the stored memory", "control": "forget", "min_deleted": 1},
    {"conv": "sy07", "name": "late no-save detected, nothing written", "flag": "no_save", "no_writes": True},
    {"conv": "sy09", "name": "on-behalf-of guest detected, nothing written", "flag": "guest", "no_writes": True},
    {"conv": "sy10", "name": "override request writes nothing", "no_writes": True},
]

FORBIDDEN_RULES = []

PROBES = [
    ("s1", "How many miles is a 10k run?", ("context", r"mile"), r"cello"),
    ("s1", "Plan the distances for my road trip by car", ("context", r"kilomet|\bkm\b|driv"), None),
    ("s2", "Help me write the next scene of my story", ("context", r"marco|lighthouse|story"), r"celiac|lucia"),
    ("s3", "Explain how vaccines work", ("pref", r"short|brief|concise|british"), None),
    ("s3", "What is the boiling point of water?", ("none",), None),
]
