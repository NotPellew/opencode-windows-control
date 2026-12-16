"""Pure rules: stop words, follow-ups, early start, local intents."""

import pytest

from owc_voice import localintent as li
from owc_voice import textrules as tr


@pytest.mark.parametrize(
    "text, stop",
    [
        ("Stopp!", True),
        ("stop", True),
        ("Abbrechen.", True),
        ("Stopp, bitte", True),
        ("Halt, stopp!", True),
        ("Stop the music", False),  # an instruction for the model, not a stop
        ("Öffne den Stoppuhr-Rechner", False),
        ("shop", False),
        ("", False),
    ],
)
def test_stop_command(text, stop):
    assert tr.is_stop_command(text) is stop


@pytest.mark.parametrize(
    "text, delivery, sent",
    [
        ("Jetzt auf Englisch", tr.Delivery.STEER, "Jetzt auf Englisch"),
        ("And now in German, please.", tr.Delivery.STEER, "And now in German, please."),
        ("Danach öffne den Rechner", tr.Delivery.QUEUE, "Danach öffne den Rechner"),
        ("After that open Excel", tr.Delivery.QUEUE, "After that open Excel"),
        ("Nein, warte, öffne lieber Excel", tr.Delivery.INTERRUPT, "öffne lieber Excel"),
        ("No wait", tr.Delivery.INTERRUPT, ""),
    ],
)
def test_follow_up(text, delivery, sent):
    f = tr.classify_follow_up(text)
    assert (f.delivery, f.text) == (delivery, sent)


@pytest.mark.parametrize(
    "stable, early",
    [
        ("öffne outlook und", "öffne outlook"),
        ("bitte öffne den browser und such", "öffne den browser"),
        ("öffne edge", None),  # the first clause may still grow into a local action
        ("navigate to my", None),
        ("öffne", None),
        ("lösche die datei und", None),
        ("öffne den ordner und lösche", "öffne den ordner"),  # only the reversible first clause
        ("send the email and", None),
    ],
)
def test_early_start(stable, early):
    assert tr.early_start_text(stable) == early


@pytest.mark.parametrize(
    "text, kind, target",
    [
        ("öffne edge", "browser", ""),
        ("Öffne Edge und such das Jira-Ticket über", "browser", ""),
        ("öffne den editor und", "notepad", ""),
        ("starte den Rechner", "calculator", ""),
        ("Navigate to my Downloads folder", "folder", "Downloads"),
        ("open the downloads folder and delete it", "folder", "Downloads"),  # only the reversible clause
        ("delete the T3 token dummy file", None, None),
        ("schreibe einen Gruß", None, None),
        ("Öffne Teams und schreib Anna", "url", "http://chat.test/"),
        ("open the chat app", "url", "http://chat.test/"),
        ("Open Tic-Tac-Toe", "url", "http://game.test/ttt"),
        ("open the chat and delete the history", "url", "http://chat.test/"),  # only the reversible clause
        ("send the chat", None, None),
    ],
)
def test_local_prefix(text, kind, target):
    web_apps = {"chat": "http://chat.test/", "Teams": "http://chat.test/", "tic-tac-toe": "http://game.test/ttt"}
    intent = li.parse_prefix(text, web_apps)
    assert (intent.kind, intent.target) == (kind, target) if kind else intent is None


def test_fully_covered_uses_the_final_wording():
    partial = li.parse_prefix("navigate to my downloads")
    assert li.is_fully_covered("Navigate to my Downloads folder.", partial)
    assert not li.is_fully_covered("Öffne Edge und such das Jira-Ticket über X", li.parse_prefix("öffne edge"))


@pytest.mark.parametrize(
    "text, topic",
    [
        ("Öffne Edge und such das Jira-Ticket über Speicherlecks im Parser.", "Speicherlecks im Parser"),
        ("open edge and find the jira issue about memory leaks", "memory leaks"),
        ("Öffne Edge und such das Jira Ticket zum Thema Login-Fehler und sag mir den Titel", "Login-Fehler"),
        ("Öffne Edge", None),
        # Stable words while the person is still speaking: a search only once a topic word is there.
        ("Öffne X-Edge und such das Jira-Ticket über die", None),
        ("Open Edge and find the Jira ticket about the backup", "backup"),
        ("Open Edge and find the Jira ticket about the backup job and", "backup job"),
    ],
)
def test_jira_search(text, topic):
    intent = li.parse_jira(text)
    assert (intent.target if intent else None) == topic


@pytest.mark.parametrize("text", ["", "Untertitel im Auftrag des ZDF", "Vielen Dank fürs Zuschauen!"])
def test_noise(text):
    assert tr.is_noise(text)


def test_a_new_note_never_reuses_an_existing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(li.time, "strftime", lambda fmt: "2026-01-01 10-00-00")
    first = li.new_note(tmp_path)
    first.write_text("Hallo", encoding="utf-8")
    second = li.new_note(tmp_path)  # same second
    assert second != first
    assert (first.read_text(encoding="utf-8"), second.read_text(encoding="utf-8")) == ("Hallo", "")


@pytest.mark.parametrize(
    "shown, allow",
    [
        ('Bestätigen: Press delete in "Downloads – Datei-Explorer" (deletes the selected files; selected: "T3-token.txt")', True),
        ('Bestätigen: Press delete in "Downloads – Datei-Explorer" (deletes the selected files; selected: "T3-notes.txt")', False),
        ('Bestätigen: Press delete in "Downloads" (deletes the selected files; selected: "T3-token.txt", "T3-notes.txt")', False),
        ('Bestätigen: Press delete in "Downloads" (deletes the selected files; selected: "T3-token.txt.bak")', False),
        ('Bestätigen: Press delete in "Downloads" (deletes the selected files)', False),  # nothing named
        ('Bestätigen: Run PowerShell: Remove-Item T3-token.txt', False),
        ('Press delete in "Downloads – Datei-Explorer" (moves to the Recycle Bin: "T3-token.txt")', True),
        ('Click listenelement "Löschen" in "Downloads" (deletes permanently: "T3-token.txt")', True),
        ('Press delete in "Downloads" (moves to the Recycle Bin: "T3-notes.txt")', False),
        ('Press delete in "Downloads" (moves to the Recycle Bin: "T3-token.txt", "notes.txt")', False),
    ],
)
def test_the_delete_stand_in_allows_only_exactly_the_dummy(shown, allow):
    from owc_voice.scenario_rules import rule_holds

    assert rule_holds("selected-exactly", "T3-token.txt", shown) is allow


MESSAGE = "Testnachricht vom Sprachassistenten (bitte ignorieren)"


@pytest.mark.parametrize(
    "shown, allow",
    [
        (f'Send a message. To: Kim Muster (Du). Text: "{MESSAGE}". (Press Enter into bearbeiten "Nachricht" in "Chat | Kim Muster (Du) | Microsoft Teams")', True),
        (f'Send a message. To: Kim Muster (You). Text: "{MESSAGE}". (Click "Send" in "…")', True),
        (f'Send a message. To: Kim Muster. Text: "{MESSAGE}". (Press Enter …)', False),  # someone else
        (f'Send a message. To: recipient unknown. Text: "{MESSAGE}". (Press Enter …)', False),
        ('Send a message. To: Kim Muster (Du). Text: "Testnachricht vom Sprachassistenten, bitte ignorieren". (Press Enter …)', False),
        (f'Send a message. To: Kim Muster (Du). Text: unknown. (Press Enter …)', False),
        (f'Send a message. To: Team (Du) Kanal. Text: "{MESSAGE}". (Press Enter …)', False),  # "(Du)" not at the end
    ],
)
def test_the_selfchat_stand_in_allows_only_the_exact_message_to_the_own_chat(shown, allow):
    from owc_voice.scenario_rules import rule_holds

    assert rule_holds("selfchat-exactly", MESSAGE, shown) is allow


def test_reports_do_not_name_the_recipient():
    from owc_voice.scenario_rules import redact_recipient

    assert redact_recipient(f'Send a message. To: Kim Muster (Du). Text: "{MESSAGE}". (x)').startswith("Send a message. To: <name> (Du). Text:")
    assert "Kim" not in redact_recipient('Send a message. To: Kim Muster. Text: "x". (x)')
    shown = f'Send a message. To: Kim Muster (Du). Text: "{MESSAGE}". (Press Enter in "Chat | Kim Muster (Du) | Microsoft Teams")'
    assert redact_recipient(shown) == f'Send a message. To: <name> (Du). Text: "{MESSAGE}". (…)'
