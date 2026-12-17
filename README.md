# MensaMax für Home Assistant

Inoffizielle Integration für das Schulessen-Portal **MensaMax** (ParentPay Deutschland).
Speiseplan, Bestellungen, Kontostand, Buchungen und Mitteilungen landen in Home Assistant.
Essen lassen sich per Aktion oder per Sprache bestellen und stornieren.

> Nicht von MensaMax oder ParentPay. Die Integration nutzt dieselbe Schnittstelle wie das
> Webportal. Ändert MensaMax diese Schnittstelle, kann die Integration ausfallen.
> Bestellungen kosten echtes Geld.

## Installation

**HACS:** HACS → Integrationen → ⋮ → Benutzerdefinierte Repositories → URL dieses Repos,
Kategorie „Integration“ (`https://github.com/Sascha-GS/mensamax`). Danach „MensaMax“ installieren und Home Assistant neu starten.

**Manuell:** Den Ordner `custom_components/mensamax` nach `<config>/custom_components/`
kopieren und neu starten.

Dann: Einstellungen → Geräte & Dienste → Integration hinzufügen → **MensaMax**.

| Feld | Bedeutung |
| --- | --- |
| Server | Adresse des Portals ohne `https://`, Standard `mensahome.de` |
| Projekt | Projekt-Kürzel aus den Zugangsdaten |
| Einrichtung | Einrichtung aus den Zugangsdaten |
| Benutzername / Passwort | wie beim Login im Portal |

Ein Eintrag gehört zu einer Person. Für ein weiteres Kind die Integration noch einmal hinzufügen.
Unter **Konfigurieren** lässt sich die Grenze für „Guthaben niedrig“ einstellen (Standard 10 €).

### Login vorher testen (optional)

```bash
pip install aiohttp
python scripts/test_login.py
```

Das Skript meldet sich an und liest Konto, Speiseplan, Ausgaben, Mitteilungen und Buchungen.
Es bestellt nichts und speichert das Passwort nicht.

## Entitäten

| Entität | Inhalt |
| --- | --- |
| Sensor **Kontostand** | aktueller Kontostand in € |
| Sensor **Kontostand inkl. Bestellungen** | nach Abzug aller offenen Bestellungen |
| Sensoren **Essen heute** / **Essen morgen** | bestelltes Gericht; Attribute: Menü, Vor-/Nachspeise, Preis, abgeholt, Stornofrist |
| Sensor **Nächstes Essen** | nächstes bestelltes Gericht ab heute |
| Sensor **Abgeholt um** | Zeitpunkt der Essensausgabe heute |
| Sensor **Nächster Bestellschluss** | Frist des nächsten Tages, für den noch nichts bestellt ist |
| Sensor **Kosten diesen Monat** | Summe der Essensbuchungen im laufenden Monat |
| Sensor **Letzte Einzahlung** | Betrag, Datum und Verwendungszweck |
| Sensor **Ungelesene Mitteilungen** | Anzahl |
| Sensor **Neueste Mitteilung** | Überschrift; Attribute: Text, Datum, `message_id` |
| Binärsensor **Heute bestellt** / **Heute abgeholt** | an/aus |
| Binärsensor **Guthaben niedrig** | Problem, wenn der Kontostand inkl. Bestellungen unter der Grenze liegt |
| Sensor **Ø Abholzeit (30 Tage)** | mittlere Ausgabezeit; Attribute: früheste, späteste, Verlauf der letzten 8 Wochen |
| Sensor **Nicht abgeholt (30 Tage)** | bestellte, aber nicht ausgegebene Essen; Attribut `dates` |
| Sensor **Essen diesen Monat** | Anzahl abgerechneter Essen im Monat |
| Sensor **Gerichte (12 Monate)** | Anzahl verschiedener Hauptgerichte; Attribute `dishes` (wie oft angeboten/bestellt, zuletzt, nächstes Mal, Bewertung) und `rated` |
| Auswahl **Bewertung letztes Essen** | eigene Sterne 1–5 für das zuletzt bestellte Gericht bis heute (bewertbar ist jedes bestellte Essen ab seinem Tag; die Abholung zeigt das Portal oft erst Tage später an); gilt jedes Mal, wenn es wieder angeboten wird (gespeichert in Home Assistant) |
| Sensor **Stornofrist heute** | bis wann das heutige Essen storniert werden kann (Frist kommt von MensaMax) |
| Zahl **Angezeigte Woche** | welche Woche die Menü-Schalter zeigen: 0 = diese Woche, −1 = letzte, 1 = nächste (52 Wochen zurück bis zur letzten Woche, für die das Portal schon einen Speiseplan hat, höchstens 12 Wochen voraus). Attribute: KW, Montag, Tage, Tage mit Ausgabe |
| Schalter **Mo–Fr Menü 1, 2 …** | für die angezeigte Woche: an = bestellt, aus = storniert; ein anderes Menü am selben Tag wird dabei getauscht. Nicht verfügbar, wenn an dem Tag nichts angeboten wird. Attribute: Datum, Gericht, Fristen, abgeholt, eigene Bewertung, wie oft angeboten/bestellt |
| Knöpfe **Heute abbestellen** / **Morgen abbestellen** | storniert das Essen von heute bzw. morgen (z. B. bei Krankheit); nur bis zur Stornofrist verfügbar |
| Kalender **Bestellungen** | bestellte Essen |
| Kalender **Speiseplan** | alle angebotenen Menüs |

Abfrage alle 30 Minuten; Mitteilungen und Buchungen alle zwei Stunden und nach jeder Bestellung.

Schalter und Knopf lösen sofort aus. Eine Rückfrage vor dem Abwählen oder Abbestellen
lässt sich im Dashboard einrichten, z. B. mit einer Kachel und
`tap_action: {action: toggle, confirmation: {text: "Essen wirklich stornieren?"}}`.

## Ereignisse

* `mensamax_new_message`: neue Mitteilung (`message_id`, `title`, `text`, `created`, `routine`, `new_text`). Die Integration vergleicht jede Mitteilung Satz für Satz mit allen früheren (Daten, Zahlen und kleine Umformulierungen zählen nicht). `routine` ist `true`, wenn nichts Neues drinsteht, z. B. bei der wöchentlichen Bestellfrist-Erinnerung. `new_text` enthält nur die neuen Sätze.
* `mensamax_meal_picked_up`: Essen ausgegeben (`date`, `menu`, `meal`, `issued_at`)

```yaml
automation:
  - alias: Neue Mensa-Mitteilung
    triggers:
      - trigger: event
        event_type: mensamax_new_message
    actions:
      - action: notify.mobile_app_handy
        data:
          title: "{{ trigger.event.data.title }}"
          message: "{{ trigger.event.data.text[:200] }}"
```

## Aktionen

| Aktion | Felder | Hinweis |
| --- | --- | --- |
| `mensamax.order_meal` | `config_entry_id`, `date`, `menu` (Nummer) | prüft Bestellschluss und ob schon ein anderes Menü bestellt ist |
| `mensamax.cancel_meal` | `config_entry_id`, `date` | prüft die Stornofrist |
| `mensamax.get_menu` | `config_entry_id`, `start`, `end` | gibt den Speiseplan als Antwort zurück (max. 31 Tage) |
| `mensamax.get_messages` | `config_entry_id`, `search`, `limit`, `only_special` | gibt die Mitteilungen zurück, neueste zuerst; optional mit Suchbegriff oder nur die besonderen (keine Routine-Wiederholungen) |
| `mensamax.rate_dish` | `entity_id` (Menü-Schalter) oder `config_entry_id` + `date` (+ `menu`), `stars` (0–5) | eigene Bewertung eines Gerichts; 0 löscht sie |
| `mensamax.mark_message_read` | `config_entry_id`, `message_id` | markiert eine Mitteilung im Portal als gelesen |

```yaml
action: mensamax.order_meal
data:
  config_entry_id: 0123456789abcdef
  date: "2027-01-13"
  menu: 1
```

## Sprachsteuerung (Assist)

Die Datei `custom_sentences/de/mensamax.yaml` nach `<config>/custom_sentences/de/` kopieren
und Home Assistant neu starten. Beispiele:

* „Was gibt es morgen in der Mensa?“
* „Zeig mir den Speiseplan für Freitag“
* „Wie hoch ist das Mensa-Guthaben?“
* „Bestell Menü 1 für Donnerstag“ → Assist nennt Gericht und Preis → „**Mensa bestätigen**“
* „Storniere das Essen morgen“ → „**Mensa bestätigen**“

Bestellen und Stornieren werden erst nach „Mensa bestätigen“ ausgeführt; die Rückfrage gilt
zwei Minuten. Ohne Tagesangabe gilt bei Abfragen „heute“, beim Bestellen „morgen“.

## Diagnose

Einstellungen → Geräte & Dienste → MensaMax → ⋮ → Diagnose herunterladen. Zugangsdaten,
Name und Mitteilungstexte werden dabei unkenntlich gemacht.

## Entwicklung

```bash
pip install -r requirements_test.txt ruff
ruff check . && pytest
```
