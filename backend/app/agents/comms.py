"""Traveller communications: multilingual message templates.

Messages are rendered per passenger from templates, so thousands of travellers
are notified instantly and deterministically. When an LLM is configured, the
Comms agent rewrites the templates per language/case once per plan (a handful of
calls, not one per passenger); every generated template is validated by
rendering it with sample data before it is used.
"""
from __future__ import annotations

import asyncio
import json
import logging
import string
from typing import Literal

from pydantic import BaseModel, Field

from ..llm.client import LLMClient, LLMUnavailable

log = logging.getLogger("comms")

Case = Literal["rebooked", "coach", "hotel", "delayed", "held"]
CASES: tuple[str, ...] = ("rebooked", "coach", "hotel", "delayed", "held")
LANGS = ("en", "es", "fr", "de", "hi")
FIELDS = {"name", "service", "reason", "itinerary", "arrival", "options_link"}

T = dict[str, dict[str, tuple[str, str]]]   # lang -> case -> (subject, body)

BUILTIN: T = {
    "en": {
        "rebooked": ("Your journey has been rebooked",
                     "Hi {name}, {service} is affected by {reason}. We have rebooked you on {itinerary}, arriving {arrival}. "
                     "Prefer another option? Choose here: {options_link}"),
        "coach": ("Replacement coach arranged",
                  "Hi {name}, {service} is affected by {reason}. A replacement coach {itinerary} will take you to your "
                  "destination, arriving around {arrival}. Other options: {options_link}"),
        "hotel": ("Overnight accommodation arranged",
                  "Hi {name}, due to {reason} we cannot get you to your destination today ({service}). A hotel and meal "
                  "vouchers are arranged and you are protected on the first service tomorrow. Options: {options_link}"),
        "delayed": ("Delay update",
                    "Hi {name}, {service} is delayed due to {reason}. New estimated arrival: {arrival}. "
                    "No action is needed. Updates: {options_link}"),
        "held": ("Your connection is being held",
                 "Hi {name}, your connecting service {service} is being held for you due to {reason}. Please proceed "
                 "directly to the gate on arrival. Estimated arrival: {arrival}."),
    },
    "es": {
        "rebooked": ("Su viaje ha sido reprogramado",
                     "Hola {name}, {service} está afectado por {reason}. Le hemos reubicado en {itinerary}, llegada {arrival}. "
                     "¿Prefiere otra opción? Elija aquí: {options_link}"),
        "coach": ("Autobús de sustitución",
                  "Hola {name}, {service} está afectado por {reason}. Un autobús de sustitución {itinerary} le llevará a su "
                  "destino, llegada aprox. {arrival}. Otras opciones: {options_link}"),
        "hotel": ("Alojamiento para esta noche",
                  "Hola {name}, debido a {reason} no podemos llevarle hoy a su destino ({service}). Le ofrecemos hotel y "
                  "vales de comida, y plaza en el primer servicio de mañana. Opciones: {options_link}"),
        "delayed": ("Actualización de retraso",
                    "Hola {name}, {service} lleva retraso por {reason}. Nueva llegada estimada: {arrival}. "
                    "No necesita hacer nada. Novedades: {options_link}"),
        "held": ("Su conexión le espera",
                 "Hola {name}, su conexión {service} le espera debido a {reason}. Diríjase directamente a la puerta "
                 "al llegar. Llegada estimada: {arrival}."),
    },
    "fr": {
        "rebooked": ("Votre voyage a été modifié",
                     "Bonjour {name}, {service} est perturbé ({reason}). Nous vous avons réservé sur {itinerary}, arrivée "
                     "{arrival}. Une autre option ? Choisissez ici : {options_link}"),
        "coach": ("Autocar de remplacement",
                  "Bonjour {name}, {service} est perturbé ({reason}). Un autocar de remplacement {itinerary} vous conduira "
                  "à destination, arrivée vers {arrival}. Autres options : {options_link}"),
        "hotel": ("Hébergement pour la nuit",
                  "Bonjour {name}, en raison de {reason}, nous ne pouvons pas vous acheminer aujourd'hui ({service}). "
                  "Hôtel et bons repas sont prévus, et vous êtes protégé sur le premier départ demain. Options : {options_link}"),
        "delayed": ("Information retard",
                    "Bonjour {name}, {service} est retardé ({reason}). Nouvelle arrivée estimée : {arrival}. "
                    "Aucune action requise. Suivi : {options_link}"),
        "held": ("Votre correspondance vous attend",
                 "Bonjour {name}, votre correspondance {service} est retenue pour vous ({reason}). Rendez-vous "
                 "directement à la porte. Arrivée estimée : {arrival}."),
    },
    "de": {
        "rebooked": ("Ihre Reise wurde umgebucht",
                     "Hallo {name}, {service} ist von {reason} betroffen. Wir haben Sie auf {itinerary} umgebucht, Ankunft "
                     "{arrival}. Lieber eine andere Option? Hier wählen: {options_link}"),
        "coach": ("Ersatzbus organisiert",
                  "Hallo {name}, {service} ist von {reason} betroffen. Ein Ersatzbus {itinerary} bringt Sie ans Ziel, "
                  "Ankunft ca. {arrival}. Weitere Optionen: {options_link}"),
        "hotel": ("Übernachtung organisiert",
                  "Hallo {name}, wegen {reason} können wir Sie heute nicht ans Ziel bringen ({service}). Hotel und "
                  "Essensgutscheine sind organisiert, Sie sind auf der ersten Verbindung morgen gebucht. Optionen: {options_link}"),
        "delayed": ("Verspätungsinformation",
                    "Hallo {name}, {service} ist wegen {reason} verspätet. Neue voraussichtliche Ankunft: {arrival}. "
                    "Keine Aktion nötig. Updates: {options_link}"),
        "held": ("Ihr Anschluss wartet",
                 "Hallo {name}, Ihr Anschluss {service} wartet wegen {reason} auf Sie. Bitte gehen Sie direkt zum "
                 "Gate. Voraussichtliche Ankunft: {arrival}."),
    },
    "hi": {
        "rebooked": ("आपकी यात्रा पुनः बुक की गई है",
                     "नमस्ते {name}, {service} {reason} से प्रभावित है। हमने आपको {itinerary} पर बुक किया है, आगमन {arrival}। "
                     "दूसरा विकल्प चाहिए? यहाँ चुनें: {options_link}"),
        "coach": ("वैकल्पिक बस की व्यवस्था",
                  "नमस्ते {name}, {service} {reason} से प्रभावित है। वैकल्पिक बस {itinerary} आपको गंतव्य तक ले जाएगी, "
                  "आगमन लगभग {arrival}। अन्य विकल्प: {options_link}"),
        "hotel": ("रात्रि ठहराव की व्यवस्था",
                  "नमस्ते {name}, {reason} के कारण आज ({service}) आपको गंतव्य तक पहुँचाना संभव नहीं है। होटल और भोजन वाउचर "
                  "की व्यवस्था है, और कल की पहली सेवा पर आपकी सीट सुरक्षित है। विकल्प: {options_link}"),
        "delayed": ("देरी की सूचना",
                    "नमस्ते {name}, {reason} के कारण {service} में देरी है। नया अनुमानित आगमन: {arrival}। "
                    "कोई कार्रवाई आवश्यक नहीं। अपडेट: {options_link}"),
        "held": ("आपकी कनेक्शन सेवा रोकी गई है",
                 "नमस्ते {name}, {reason} के कारण आपकी कनेक्शन सेवा {service} आपके लिए रोकी गई है। आगमन पर सीधे गेट पर "
                 "जाएँ। अनुमानित आगमन: {arrival}।"),
    },
}

SAMPLE = {"name": "Alex", "service": "AX101 LON-PAR", "reason": "a thunderstorm", "itinerary": "AX105 dep 18:10",
          "arrival": "19:25", "options_link": "https://example.test/rebook/OFR-1"}


def valid_template(subject: str, body: str) -> bool:
    try:
        used = {f for _, f, _, _ in string.Formatter().parse(body) if f}
        if not used <= FIELDS or "name" not in used:
            return False
        rendered = body.format(**SAMPLE) + subject.format(**SAMPLE)
        if "{" in rendered or "}" in rendered:   # stray / escaped braces would reach the traveller
            return False
        return 0 < len(body) <= 600 and 0 < len(subject) <= 120
    except (KeyError, IndexError, ValueError):
        return False


class LangTemplates(BaseModel):
    templates: dict[str, list[str]] = Field(
        description="case -> [subject, body]; body may use only the placeholders {name} {service} {reason} "
                    "{itinerary} {arrival} {options_link}")


def builtin_templates(langs: set[str]) -> tuple[T, dict[str, str]]:
    return ({lang: dict(BUILTIN.get(lang, BUILTIN["en"])) for lang in langs}, {lang: "rules" for lang in langs})


async def build_templates(llm: LLMClient, langs: set[str], disruption_context: str) -> tuple[T, dict[str, str]]:
    """Returns (templates, source_by_lang)."""
    out, source = builtin_templates(langs)
    if not llm.enabled:
        return out, source

    async def one(lang: str) -> None:
        reference = {c: BUILTIN["en"][c][1] for c in CASES}
        prompt = (
            f"Write empathetic, clear passenger notification templates in language '{lang}' for this disruption: "
            f"{disruption_context}. Return templates[case] = [subject, body] for cases: {', '.join(CASES)}. "
            f"Body max 400 characters, no promises beyond the facts, must contain {{name}}, and may use only "
            f"these placeholders: {', '.join('{' + f + '}' for f in sorted(FIELDS))}. "
            f"English reference bodies: {json.dumps(reference, ensure_ascii=False)}"
        )
        try:
            r = await llm.json("You write customer communications for a transport operator.", prompt, LangTemplates)
        except LLMUnavailable:
            return
        used_llm = False
        for case in CASES:
            pair = r.templates.get(case)
            if pair and len(pair) == 2 and valid_template(pair[0], pair[1]):
                out[lang][case] = (pair[0], pair[1])
                used_llm = True
        if used_llm:
            source[lang] = "llm"

    # Languages in parallel (the client caps concurrency).
    await asyncio.gather(*(one(lang) for lang in sorted(langs)))
    return out, source


def render(templates: T, lang: str, case: str, **fields: str) -> tuple[str, str]:
    subj, body = (templates.get(lang) or BUILTIN.get(lang) or BUILTIN["en"]).get(case) or BUILTIN["en"][case]
    try:
        return subj.format(**fields), body.format(**fields)
    except (KeyError, IndexError, ValueError):
        s, b = BUILTIN["en"][case]
        return s.format(**fields), b.format(**fields)
