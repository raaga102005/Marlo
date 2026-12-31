"""The Reader without the AI: a stand-in answers, so these tests need no key and cost nothing."""

import json
from decimal import Decimal

import pytest

from marlo.bench import load_open, run
from marlo.bench.scoring import CORRECT
from marlo.forms import Form, FormItem, Message, NotSetUp
from marlo.records.lookups import _words
from marlo.reader import (DEFAULT_MODEL, INSTRUCTIONS, KEY, NUMBER_WORDS, PAUSES, PRICES, Answer, ReaderFailed,
                          _TryAgain, ask_gemini, make_reader, to_form)


def answer(*items, is_order=True, customer=None):
    names = ("item", "quantity_text", "quantity", "unit")
    return json.dumps({"is_order": is_order, "customer": customer,
                       "items": [dict(zip(names, i, strict=True)) for i in items]})


def reader(*answers):
    """A reader whose AI gives these answers in turn. Returns it with its questions and pauses."""
    left, questions, pauses = list(answers), [], []

    def ask(model, question):
        questions.append(question)
        got = left.pop(0)
        if isinstance(got, Exception):
            raise got
        return Answer(got, 1000, 100)

    return make_reader(DEFAULT_MODEL, ask, pauses.append), questions, pauses


GOOD = answer(("cheeni", "2", 2, "bori"))


# Only what the customer wrote gets through

def one(message, *item):
    return to_form(answer(item), message).items[0]


def test_a_faithful_answer_is_kept_whole():
    assert to_form(answer(("cheeni", "2", 2, "bori"), ("जीरा", "ढाई", 2.5, "किलो"), customer="Sharma ji"),
                   "Sharma ji: 2 bori cheeni, ढाई किलो जीरा") == Form(True, (
                       FormItem("cheeni", 2, "bori"), FormItem("जीरा", "2.5", "किलो")), "Sharma ji")


@pytest.mark.parametrize("message, item, expected", [
    ("5 kg dal", ("toor dal", "5", 5, "kg"), FormItem(None, 5, "kg")),           # a guessed product
    ("maggi 3", ("maggi", "3", 3, "packet"), FormItem("maggi", 3)),              # a guessed unit
    ("cheeni bhej do", ("cheeni", None, 1, None), FormItem("cheeni")),           # a guessed amount
    ("cheeni bhej do", ("cheeni", "1", 1, None), FormItem("cheeni")),            # with made-up proof
    ("cheeni 12 kg", ("cheeni", "12", 21, "kg"), FormItem("cheeni", None, "kg")),  # digits misread
    ("cheeni ५ किलो", ("cheeni", "५", 6, "किलो"), FormItem("cheeni", None, "किलो")),
    ("do kilo cheeni", ("cheeni", "do", 10, "kilo"), FormItem("cheeni", None, "kilo")),
    ("ek darjan sabun", ("sabun", "ek", 12, "darjan"), FormItem("sabun", None, "darjan")),
    ("डेढ़ किलो जीरा", ("जीरा", "डेढ़", 2.5, "किलो"), FormItem("जीरा", None, "किलो")),
    ("cheeni 0 kg", ("cheeni", "0", 0, "kg"), FormItem("cheeni", None, "kg")),
    ("चीनी 2 किलो", ("cheeni", "2", 2, "किलो"), FormItem(None, 2, "किलो")),        # changed the script
])
def test_what_the_customer_did_not_write_is_blanked(message, item, expected):
    assert one(message, *item) == expected


@pytest.mark.parametrize("message, item, expected", [
    ("jeera 2kg", ("jeera", "2", 2, "kg"), FormItem("jeera", 2, "kg")),
    ("Cheeni 1,000 KG", ("cheeni", "1,000", 1000, "kg"), FormItem("cheeni", 1000, "kg")),
    ("chawal ५ किलो", ("chawal", "५", 5, "किलो"), FormItem("chawal", 5, "किलो")),
    ("Dhai kilo jeera", ("jeera", "dhai", 2.5, "kilo"), FormItem("jeera", "2.5", "kilo")),
    ("saadhe teen kilo jeera", ("jeera", "saadhe teen", 3.5, "kilo"), FormItem("jeera", "3.5", "kilo")),
    ("2.5 kg jeera", ("jeera", "2.5", 2.5, "kg"), FormItem("jeera", "2.5", "kg")),
    ("Parle-G 5 wala 2 peti", ("parle g 5 wala", "2", 2, "peti"), FormItem("parle g 5 wala", 2, "peti")),
])
def test_faithful_copies_are_not_blanked(message, item, expected):
    assert one(message, *item) == expected


def test_a_customer_the_message_does_not_name_is_blanked():
    assert to_form(answer(("cheeni", "2", 2, "bori"), customer="Sharma Sweets"), "sharma ji 2 bori cheeni").customer is None


# When the AI is down or returns nonsense

@pytest.mark.parametrize("nonsense", [
    "", "sorry", "[]", "null", '{"is_order": true}', '{"is_order": "yes", "customer": null, "items": []}',
    answer(("cheeni", "2", "2", "bori")), answer((7, "2", 2, "bori")), answer(("cheeni", "2", 2, "bori"), is_order=False),
    '{"is_order": true, "customer": null, "items": [null]}',
    '{"is_order": true, "customer": null, "items": [{"item": "cheeni", "quantity_text": "2", "quantity": NaN, "unit": "bori"}]}',
])
def test_nonsense_is_tried_again(nonsense):
    read, questions, pauses = reader(nonsense, GOOD)
    assert read(Message("2 bori cheeni")).answer.items == (FormItem("cheeni", 2, "bori"),)
    assert len(questions) == 2 and pauses == [PAUSES[0]]


def test_it_gives_up_after_two_more_tries():
    read, questions, pauses = reader("no", _TryAgain("down"), "no", GOOD)
    with pytest.raises(ReaderFailed):
        read(Message("2 bori cheeni"))
    assert len(questions) == 3 and pauses == list(PAUSES)


def test_it_waits_as_long_as_the_ai_asks_but_not_forever():
    read, _, pauses = reader(_TryAgain("busy", 17), _TryAgain("busy", 4000), GOOD)
    read(Message("2 bori cheeni"))
    assert pauses == [17, 60]


def test_failed_tries_are_paid_for_too():
    price_in, price_out = PRICES[DEFAULT_MODEL]
    once = (1000 * price_in + 100 * price_out) / 1_000_000
    assert reader(GOOD)[0](Message("2 bori cheeni")).cost_usd == once
    assert reader("no", GOOD)[0](Message("2 bori cheeni")).cost_usd == 2 * once


# Settings

def test_a_missing_key_stops_the_bench_instead_of_failing_every_message(shop, monkeypatch):
    monkeypatch.delenv(KEY, raising=False)
    with pytest.raises(NotSetUp, match=KEY):
        run(make_reader(DEFAULT_MODEL), load_open(shop), shop)


def test_an_unknown_model_is_refused_because_its_cost_is_unknown():
    with pytest.raises(NotSetUp, match="No price"):
        make_reader("gemini-nonsense")


class Refuses:
    def __init__(self, status, text=""):
        self.status, self.text, self.interactions = status, text, self

    def create(self, **_):
        error = RuntimeError(self.text)
        error.status_code = self.status
        raise error


@pytest.mark.parametrize("status, kind", [(400, NotSetUp), (403, NotSetUp), (404, NotSetUp), (429, _TryAgain),
                                          (500, _TryAgain), (503, _TryAgain), (None, _TryAgain)])
@pytest.mark.parametrize("wait", ["'retryDelay': '17s'", "Rate limit exceeded. Please retry in 17s or"])
def test_only_passing_trouble_is_tried_again(status, kind, wait, monkeypatch):
    monkeypatch.setenv(KEY, "x")
    monkeypatch.setattr("marlo.reader._client", lambda key: Refuses(status, wait))
    with pytest.raises(kind) as e:
        ask_gemini(DEFAULT_MODEL, "hi")
    if kind is _TryAgain:
        assert e.value.pause == 18


def test_a_used_up_daily_limit_stops_at_once(monkeypatch):
    monkeypatch.setenv(KEY, "x")
    monkeypatch.setattr("marlo.reader._client", lambda key: Refuses(429, "500 requests per day. Please retry in 18h54m31s"))
    with pytest.raises(NotSetUp, match="used up"):
        ask_gemini(DEFAULT_MODEL, "hi")


# Privacy, and an honest test

def test_the_phone_number_is_not_sent():
    read, questions, _ = reader(GOOD)
    read(Message("2 bori cheeni", "+91 00000 00001"))
    assert "00000" not in questions[0] and "a customer" in questions[0]


def test_the_instructions_do_not_contain_test_messages(shop):
    for case in load_open(shop):
        assert case.message.text.casefold() not in INSTRUCTIONS.casefold(), case.message_id


def test_the_checks_never_spoil_a_correct_answer(shop):
    """If the AI answered every open message perfectly, the bench would call every one correct."""
    cases = load_open(shop)
    by_message = {c.message.text: c for c in cases}

    def ask(_, question):
        case = by_message[question.split("Message: ", 1)[1]]
        text = case.message.text

        def amount(quantity):
            """The words behind an amount: its digits, its number word, or else any other word."""
            if quantity is None or f"{quantity:f}" in text:
                return quantity and f"{quantity:f}"
            words = [w for w in text.split() if not any(c.isdigit() for c in w)]
            exact = [w for w in words if NUMBER_WORDS.get(_words(w)) == quantity]
            return (exact or [w for w in words if _words(w) and _words(w) not in NUMBER_WORDS])[0]

        return Answer(answer(*(
            (l.item, amount(l.quantity), None if l.quantity is None else float(l.quantity), l.unit)
            for l in case.lines), is_order=case.is_order, customer=case.customer))

    report = run(make_reader(DEFAULT_MODEL, ask), cases, shop)
    assert [(r.case.message_id, r.problems) for r in report.results if r.problems] == []
    assert report.count(CORRECT) == 70


def test_gemma_is_asked_without_the_setting_it_refuses(monkeypatch):
    sent = {}

    def call(**request):
        sent[request["model"]] = request["generation_config"]
        raise _TryAgain("enough")
    monkeypatch.setattr("marlo.reader.call_gemini", call)
    for model in ("gemma-4-31b-it", "gemini-3.5-flash-lite"):
        with pytest.raises(_TryAgain):
            ask_gemini(model, "a question")
    assert "thinking_level" not in sent["gemma-4-31b-it"] and sent["gemini-3.5-flash-lite"]["thinking_level"] == "low"
