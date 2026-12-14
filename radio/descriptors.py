"""Split a caption into descriptors, and write a caption halfway between two of them."""

from __future__ import annotations

import random
import re

from .schema import Fields

INSTRUMENTS = """
accordion acoustic bagpipe bagpipes bandoneon banjo bass bassline bassoon bell bells bongo bongos bouzouki brass
cajon castanets celesta cello cellos chime chimes choir clap claps clarinet clave claves conga congas cowbell cymbal
cymbals darbuka djembe drum drums drumkit erhu fiddle flute flutes glockenspiel gong guitar guitars guzheng handpan
harmonica harp harpsichord hi-hat hi-hats horn horns kalimba kick koto lute mandolin marimba mellotron oboe organ oud
pad pads percussion piano rhodes sampler sax saxophone shaker shakers sitar snare strings sub-bass subbass
synth synths synthesizer synthesizers tabla tambourine theremin timpani tom toms trombone trumpet trumpets tuba
turntable ukulele vibraphone viola violin violins whistle woodwind woodwinds wurlitzer xylophone zither 808 808s 909
arpeggio arpeggios arpeggiator bodhran gaita hurdy-gurdy cavaquinho
""".split()
MOODS = """
aggressive airy angry anthemic anxious beautiful bittersweet bouncy bright calm carefree cheerful cinematic confident
contemplative cozy dark delicate determined dramatic dreamy driving eerie elegant emotional energetic epic ethereal
euphoric explosive expressive fierce frantic fun gentle gloomy groovy happy haunting high-energy hopeful hypnotic
intense intimate introspective joyful laid-back laidback light lively lonely lush melancholic melancholy mellow
meditative moody mysterious mystical nocturnal nostalgic ominous optimistic passionate peaceful playful powerful
quiet rebellious reflective relaxed relaxing restless romantic sad sensual serene slow smooth solemn soothing sparse
spiritual still stormy sultry tender tense tranquil triumphant uplifting urgent warm wistful
""".split()
PRODUCTION = """
analog analogue clean close-mic compressed crackle crisp delay dry echo filtered gated hi-fi hifi live lo-fi lofi mix
mixdown overdriven polished production punchy raw recording reverb reverberant saturated saturation sidechain
sidechained spacious stereo studio tape texture textures vintage vinyl
""".split()
GENRES = """
afrobeat ambient americana bachata ballad baroque bebop bluegrass blues bolero boogie bossa breakbeat celtic chillout
chillwave chiptune classical country cumbia dancehall darkwave disco downtempo drone dub dubstep edm electro electronica
electropop fado flamenco folk funk fusion gospel grime grunge hardcore hip-hop hiphop hop house idm indie industrial jazz
jungle krautrock latin merengue metal metalcore minimalism motown neoclassical new-age opera orchestral pop post-rock
psychedelia psychedelic punk r&b reggae reggaeton rock rockabilly salsa samba shoegaze ska soul swing synthpop synthwave
tango techno trance trap trip-hop vaporwave waltz
""".split()
VOICES = "a-cappella baritone falsetto rap rapped rapper singer singing soprano tenor vocal vocals voice voices".split()
TEMPO = re.compile(r"\b(\d{2,3}\s*(?:-|–|to)?\s*\d{0,3}\s*bpm|bpm|tempo|mid-tempo|uptempo|downbeat)\b", re.I)

# Words this user's own languages use for the same things: the model was trained on English captions.
TRANSLATIONS = {
    "acordeón": "accordion", "acústica": "acoustic", "acústico": "acoustic", "agresivo": "aggressive",
    "alegre": "cheerful", "arpa": "harp", "baixo": "bass", "bajo": "bass", "batería": "drums",
    "brillante": "bright", "cálida": "warm", "cálido": "warm", "caixa de ritmos": "drum machine",
    "caja de ritmos": "drum machine", "chelo": "cello", "contrabaixo": "upright bass",
    "contrabajo": "upright bass", "coro": "choir", "corda": "strings", "cordas": "strings",
    "cuerdas": "strings", "eléctrica": "electric", "electrónica": "electronic", "enérgica": "energetic",
    "enérgico": "energetic", "escura": "dark", "escuro": "dark", "oscura": "dark", "oscuro": "dark",
    "espacioso": "spacious", "espazoso": "spacious", "etéreo": "ethereal", "flauta": "flute",
    "frauta": "flute", "guitarra": "guitar", "guitarras": "guitars", "intenso": "intense",
    "íntimo": "intimate", "lenta": "slow", "lento": "slow", "melancólica": "melancholic",
    "melancólico": "melancholic", "metais": "brass", "metales": "brass", "nocturno": "nocturnal",
    "onírico": "dreamy", "órgano": "organ", "percusión": "percussion", "relaxado": "relaxed",
    "relajado": "relaxed", "saxofón": "saxophone", "sintetizador": "synthesizer",
    "sintetizadores": "synthesizers", "sombrío": "gloomy", "suave": "gentle", "suaves": "gentle",
    "teclado": "keyboard", "tranquila": "calm", "tranquilo": "calm", "triste": "sad",
    "trompeta": "trumpet", "violín": "violin", "violíns": "violins", "violines": "violins",
}  # fmt: skip

CALM = set(
    "airy calm contemplative cozy delicate gentle intimate laid-back laidback meditative mellow peaceful quiet "
    "reflective relaxed relaxing serene slow solemn soothing sparse still tender tranquil".split()
)
LIVELY = set(
    "aggressive angry anthemic bouncy driving energetic euphoric explosive fierce frantic high-energy intense lively "
    "powerful rebellious restless triumphant urgent".split()
)
ADJECTIVES = {*MOODS, "acoustic", "electric", "electronic"}
FEWEST_INSTRUMENTS, MOST_INSTRUMENTS = 2, 7
LONGEST_CAPTION = 450


def tokens(text: str) -> list[str]:
    return re.findall(r"[\w'&-]+", text.lower())


def translate(text: str) -> str:
    for word in sorted(TRANSLATIONS, key=len, reverse=True):
        text = re.sub(rf"\b{word}\b", TRANSLATIONS[word], text, flags=re.I)
    return text


def english_order(part: str) -> str:
    """ "guitar electric", translated word by word, as "electric guitar"."""
    found = part.split()
    if len(found) == 2 and found[1].lower() in ADJECTIVES and found[0].lower() in INSTRUMENTS:
        return f"{found[1]} {found[0].lower()}"
    return part


def extract_fields(caption: str) -> Fields:
    """Best-effort split of a free caption. The user can correct it, or give the fields."""
    fields = Fields()
    loose = []
    text = re.sub(r"\b(?:with|featuring|con)\b", ",", translate(caption))
    for phrase in re.split(r"[.,;:|/\n]+|\s[-–—]\s", text):
        # "drums and bass" names two things; "slow and gentle" too.
        for part in re.split(r"\s+(?:and|e|y)\s+|\s*&\s+", phrase):
            part = re.sub(r"^(?:an?|the|some|un|unha|una|of)\s+", "", part.strip(" \"'()[]!"), flags=re.I)
            part = english_order(part)
            found = set(tokens(part))
            if not found or TEMPO.search(part) or found & {"instrumental"} and len(found) <= 2:
                continue
            if found & set(VOICES):
                if not found & {"no", "without", "sen", "sin"}:
                    fields.voice = fields.voice or part
            elif found & set(GENRES) and not found & (set(INSTRUMENTS) - {"acoustic"}) and not fields.genre:
                fields.genre = part
            elif len(found) > 7:
                loose.append(part)
            elif found & set(PRODUCTION) and not found & (set(INSTRUMENTS) - {"acoustic"}):
                fields.production.append(part)
            elif found & (set(INSTRUMENTS) - {"acoustic"}):
                fields.instruments.append(part)
            elif found & set(MOODS):
                # "dreamy ambient electronica" is a style; "warm" or "calm mood" is a mood.
                rest = found - set(MOODS) - {"mood", "feel", "vibe", "atmosphere", "very", "tone"}
                if rest and not fields.genre:
                    fields.genre = part
                else:
                    fields.mood.append(re.sub(r"\s+(?:mood|feel|vibe|atmosphere|tone)$", "", part, flags=re.I))
            else:
                loose.append(part)
    if not fields.genre and loose:
        fields.genre = loose.pop(0)
    if not fields.genre:
        named = [*fields.mood[:1], *fields.instruments[:1]]
        fields.genre = f"{' '.join(named)} music" if named else caption.strip()[:60]
    for name in ("instruments", "mood", "production"):
        unique = {}
        for value in getattr(fields, name):
            unique.setdefault(value.lower(), value)
        setattr(fields, name, list(unique.values()))
    return fields


def staggered(start: list[str], end: list[str], t: float, rng: random.Random, fewest=0, most=99) -> list[str]:
    """Items of `start` leave and items of `end` arrive one by one; common items stay."""

    def thresholds(items):
        order = list(range(len(items)))
        rng.shuffle(order)
        # Spread over the middle of the journey, so that both ends are the user's own words.
        return {items[i]: 0.12 + 0.76 * (place + rng.random()) / len(items) for place, i in enumerate(order)}

    known = {item.lower() for item in end}
    common = {item.lower() for item in start if item.lower() in known}
    leaving = thresholds([item for item in start if item.lower() not in common])
    arriving = thresholds([item for item in end if item.lower() not in common])
    # Positive: how long the item has been in (or still stays); negative: how far it is from it.
    margin = {item: 2.0 for item in end if item.lower() in common}
    margin.update({item: at - t for item, at in leaving.items()})
    margin.update({item: t - at for item, at in arriving.items()})
    ranked = sorted(margin, key=margin.get, reverse=True)
    count = min(most, max(fewest, sum(1 for item in ranked if margin[item] > 0)))
    chosen = set(ranked[:count])
    return [item for item in [*start, *end] if item in chosen and chosen.discard(item) is None]


def without_contradictions(moods: list[str], lively: bool) -> list[str]:
    """Drop calm words from lively music and the other way round."""
    unwanted = CALM if lively else LIVELY
    present = {word for mood in moods for word in tokens(mood)}
    if not (present & CALM and present & LIVELY):
        return moods
    return [mood for mood in moods if not set(tokens(mood)) & unwanted]


def inline(genre: str) -> str:
    """A genre in the middle of a sentence; R&B and EDM keep their capitals."""
    return genre[:1].lower() + genre[1:] if genre[1:2].islower() else genre


def blend(start: Fields, end: Fields, t: float, seed: int) -> Fields:
    """The descriptors at position `t`. The same seed always gives the same changes."""
    rng = random.Random(f"{seed}:fields")
    instruments = staggered(start.instruments, end.instruments, t, rng, FEWEST_INSTRUMENTS, MOST_INSTRUMENTS)
    mood = staggered(start.mood, end.mood, t, rng, 1, 4)
    production = staggered(start.production, end.production, t, rng, 0, 3)
    if t < 0.3 or start.genre.lower() == end.genre.lower():
        genre = start.genre
    elif t > 0.7:
        genre = end.genre
    elif t < 0.5:
        genre = f"{start.genre} with {inline(end.genre)} undertones"
    else:
        genre = f"{end.genre} blended with {inline(start.genre)}"
    if not 0 < t < 1:
        genre = end.genre if t else start.genre
    leading = end if t >= 0.5 else start
    lively = any(set(tokens(text)) & LIVELY for text in leading.mood)
    mood = without_contradictions(mood, lively)
    if 0.25 < t < 0.75:
        before = any(set(tokens(text)) & LIVELY for text in start.mood)
        after = any(set(tokens(text)) & LIVELY for text in end.mood)
        if after and not before:
            mood.append("slowly gathering momentum")
        elif before and not after:
            mood.append("slowly settling down")
    return Fields(genre, (end if t >= 0.5 else start).voice, instruments, mood, production)


def listed(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}" if items else ""


def sentence(text: str) -> str:
    return text[:1].upper() + text[1:] + "." if text else ""


def boundary_sentence(instrumental: bool) -> str:
    """Ask for an edge the next song can fade over. Tags alone do not reach an instrumental."""
    voice = "" if instrumental else " without vocals"
    return (
        f"Opens with a sparse intro{voice} and closes with a long outro{voice} "
        "where the drums drop out and the sound slowly fades to silence."
    )


def compose(fields: Fields, instrumental: bool) -> str:
    """One caption of at most LONGEST_CAPTION characters, unless the genre alone is longer."""
    mood, production = list(fields.mood), list(fields.production)
    while True:
        voice = "Instrumental, no vocals" if instrumental else fields.voice
        feeling = f"{listed(mood)} mood" if mood else ""
        text = " ".join(
            filter(
                None,
                [
                    sentence(fields.genre),
                    sentence(voice),
                    sentence(listed(fields.instruments)),
                    sentence(feeling),
                    sentence(listed(production)),
                    boundary_sentence(instrumental),
                ],
            )
        )
        if len(text) <= LONGEST_CAPTION or not (production or len(mood) > 1):
            return text
        (production or mood).pop()
