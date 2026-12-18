"""Strict English fixture rubric. Never generates an answer or supplies bank facts."""
import re


def grade(text, rule, supplied, threshold, inclusive):
    match = re.match(r"^(yes|no)[,.! ]+(.+)$",text.strip(),re.I)
    if not match:
        return "incomplete"
    if (match[1].lower()=="yes") != (supplied<threshold or (inclusive and supplied==threshold)):
        return "unsupported"
    if match[2] != rule:
        return "incomplete" if match[2] in rule else "unsupported"
    return "supported"
