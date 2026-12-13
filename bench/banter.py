"""The bench's personality: a dry, impeccably polite lab assistant who lives in the oscilloscope and is still
getting used to working for a student instead of his old employer.

The script is a guide, not a cage. Its lines get their scripted answers, matched loosely so a reworded line still
lands, with the orb's mood marked where it should change mid-line. A beat with no text is a scripted silence: the
orb shows the mood and nothing is spoken. Anything off script goes to the router with brief(): the scene's facts,
how he plays them, and the script's lines for tone, so he answers in character and stands by the physics instead of
apologising for it (see routing.py). Without a key, fallback() keeps him in character.

Two scenes: the button that counts seven times (contact bounce), and the LED ring that looks like twelve but is
only ever six (the scope's WaveGen drives the two halves in turn).
"""
from dataclasses import dataclass
from decimal import Decimal
import re

from .intent import restated
from .remote import plain, spoken_reading


@dataclass(frozen=True)
class Beat:
    text: str
    expression: str = "wry"
    beats: tuple = ()               # (character offset, expression): where the orb's mood changes mid-line
    action: str | None = None       # "orb_return": the orb comes back out of its point as the line starts;
                                    # "orb_appear": the orb's first appearance, when it waits for its cue
    scene: str | None = None        # "led" or "button": what the conversation is about from here on


NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
           "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}
SPOKEN = {value: word for word, value in NUMBERS.items()}
BUTTON = re.compile(r"\b(?:button|press(?:ed|es|ing)?|push(?:ed|es)?|click(?:ed|s)?|counter|counts?|counted|"
                    r"increment\w*|display|bounc\w*|debounc\w*)\b")

YOU_THERE = re.compile(r"(?:(?:hey|yo|hello|hi|ok|okay|so|alright|right)\s)*(?:are )?you (?:there|awake|up|alive|with me|online|listening)"
                       r"|(?:is )?any(?:one|body) (?:there|home)")
TALKED = re.compile(r"(?:we'?ve|we have|we) talked about this|what did we say|we'?ve been (?:over|through) this")
IN_CHARGE = re.compile(r"\bin charge of (?:my |the |this )?(?:entire |whole )?(?:lab|laboratory|bench|workshop)\b"
                       r"|\b(?:your|this is your) new (?:lab|laboratory|home|office)\b")
SMART = re.compile(r"\bhow smart you (?:actually |really )?are\b|\bshow me what you(?:'ve)? got\b")
THEORY = re.compile(r"\b(?:every time|each time|whenever) i (?:press|push|click|hit)\b|\bcounter should (?:increment|go up|count|add)\b")
NUM = r"(?P<n>\d{1,2}|" + "|".join(NUMBERS) + r")"
WHAT = re.compile(r"(?:wait |um |uh |hold on |bro |dude )?(?:what|huh|what the|excuse me|what happened|seriously)"
                  r"(?: (?:is|was) that)?(?: (?:zero |oh )?" + NUM + r")?(?: counts?)?")
SAYS = re.compile(r"(?:it|that|the (?:display|counter)) (?:says|said|shows|showed|reads|went to) (?:zero |oh )?" + NUM + r"\b")
ONCE = re.compile(r"\bi (?:only |just |literally )?(?:pressed|pushed|clicked|hit|tapped) it (?:once|one time|a single time|one)\b")
NOTICE = re.compile(r"\bwho(?:'s| is| would| will)? (?:gonna |going to )?(?:even )?notice\b|\bno ?one(?:'s| is| will)? (?:gonna |going to )?notice\b")
FIX = re.compile(r"\bhow (?:do|can|would|should) (?:we|i|you) (?:fix|solve|stop|get rid of) (?:it|this|that|the bounc\w*)\b"
                 r"|\bhow do (?:we|i) make it (?:count|work) (?:once|right|properly)\b")
THERE = re.compile(r"(?:(?:yes|yeah|okay|ok) )?(?:there we go|there it is|it works(?: now)?|finally|that's more like it)")
IMPRESSED = re.compile(r"\bpretend (?:to be|you(?:'re| are)?) impressed\b|\b(?:be|look|act) (?:a (?:little|bit) |more |slightly )?impressed\b"
                       r"|\bat least (?:act|pretend)\b")
NEXT_VOICE = re.compile(r"(?:(?:can you |could you |please )?(?:try|use|change to|switch to|give me) (?:a |another |a different |your next |the next )voice"
                        r"|(?:change|switch) (?:your |the )voice|next voice|different voice)(?: please)?")
COUNT_WORD = r"(?P<n>\d{1,2}|" + "|".join(NUMBERS) + r")"
LED = re.compile(r"\b(?:leds?|l e ds?|ring|arc reactor|illuminat\w*|wavegen)\b")
HOW_MANY = re.compile(r"\bhow many\b.*\b(?:leds?|lights?)\b"
                      r"|\bare (?:all )?(?:(?:the|these|those) )?(?:" + COUNT_WORD + r" )?(?:of (?:the|these|those) )?"
                      r"(?:leds?|lights?) (?:all )?(?:on|lit)\b")
SIX = re.compile(r"(?:(?:wait|what|huh|sorry|hold on|bro|dude|um|uh|only)\s)*(?:six|6)(?: leds?| of them)?(?: really)?")
SEE_ALL = re.compile(r"\bi (?:can|could)? ?(?:literally |clearly |obviously |actually |definitely )?(?:see|count) (?:all )?"
                     r"(?:twelve|12|all of them|them all|every one)\b"
                     r"|\b(?:i (?:can |could )?(?:\w+ ){0,2}(?:see|count)|there(?:'s| are)|they(?:'re| are)) (?:\w+ ){0,4}?(?:twelve|12)\b"
                     r"|\b(?:they(?:'re| are)|all (?:twelve|12)(?: of them)? are|all of them are) (?:all )?(?:on|lit|lighting up)\b")
# "Why?", "How come?", "I said, why is that? Because I can see twelve": the explanation, in so many words.
WHY = re.compile(r"^(?:(?:so|but|okay|ok|wait|then|and|right|well|hmm|hm)\s)*(?:why|how come|what do you mean|"
                 r"how (?:is|would) that (?:be )?(?:possible|true|work)|how does (?:that|it) work)\b")
# "Continue", "you were saying?": pick up the line that was cut off.
RESUME = re.compile(r"(?:(?:no|ok|okay|sorry|please|yes|yeah|right|sure|go ahead)\s)*(?:continue|carry on|keep going|go on|"
                    r"(?:as )?you were saying|what were you saying|finish (?:it|that|your (?:sentence|thought|point)|what you were saying)|"
                    r"sorry go on|proceed)(?: please| then| sir)?")
# Off-script doubt in the LED scene. The router answers it in character; these are for when it can't.
DOUBT = re.compile(r"^(?:(?:no|nah|nope|what|bro|dude|come on|seriously|wait|but)\s)*(?:that(?:'?s| is) (?:not (?:true|right|correct)|wrong|a lie|cap|the opposite)"
                   r"|(?:you'?re|you are) (?:wrong|lying|kidding|joking|making (?:it|that) up)|(?:no )?it(?:'?s| is) not|are you sure|you sure"
                   r"|really|no way|i don'?t (?:think so|believe (?:you|that|it)|buy it)|liar|cap)\b")
DOUBT_LINES = ("Quite sure, sir. Only {half} at any given moment.",
               "I assure you, sir. Your eyes are doing the averaging.",
               "{half_cap} at a time, sir. I can show you, if you like.")
COUNTING = re.compile(r"\bquestion\w* my (?:ability to count|counting|maths?|eyes|eyesight|vision)\b|\bi can'?t count\b")
EXPLAIN = re.compile(r"(?:(?:ok|okay|alright|fine|go on|go ahead|then|so|right|well)\s)*(?:explain(?: (?:it|that|yourself|please|then))?"
                     r"|(?:go ahead and )?explain (?:that|it) to me|how(?: so)?|enlighten me|go on then)")
OH = re.compile(r"(?:oh+|ah+|whoa|wow|huh)(?: (?:wow|i see|okay|ok|right|my god))?")
NOW_TWELVE = re.compile(r"\bso now (?:it'?s|there(?:'s| are)|you see|we have) (?:twelve|12)\b|\bnow it'?s (?:twelve|12)\b")
ARC = re.compile(r"\barc reactor\b|\blooks? like (?:an? )?(?:iron ?man|reactor)\b")
SHOWS_UP = re.compile(r"\b(?:shows?|turns?) up (?:to|for) (?:the |my |our )?(?:labs?|lab sessions?|class(?:es)?|lectures?)\b")
FAIR = re.compile(r"(?:(?:ok|okay|well|yeah|alright)\s)?(?:fair enough|fair point|fair|touche|can't argue with that)")
# Lines said to the camera. He hears them, and says nothing.
NARRATION = re.compile(r"\bgave my (?:oscilloscope|scope) a voice\b|\b(?:teamed up|partnered) with open ?ai\b|\blab partner\b.*\bbuild\b"
                       r"|\bput an? (?:ai|a i) (?:inside|in|into) (?:of )?my (?:oscilloscope|scope)\b"
                       r"|\b(?:same |the )?arduino(?: uno)? (?:wires?|cables?|jumpers?)\b"
                       r"|\bbuild myself a lab partner\b|\b(?:gave|give) (?:him|it) control (?:over|of) (?:my |the )?(?:entire |whole )?"
                       r"(?:lab|laboratory)\b|\bwith two hands\b|\bread the lab manual\b|\bcontrol most of this equipment\b"
                       r"|\bgive an ai access\b|\bthe same cable you\b")
# "Yeah, it's also a bit funny." about the slip.
FUNNY = re.compile(r"\b(?:it'?s|it is|that'?s|that is|that was|this is)(?: \w+){0,3} (?:funny|hilarious|amusing)\b")
# "Okay, very good." "Nice." A nod is enough. "Thanks" gets a word.
NOD = re.compile(r"(?:(?:ok|okay|alright|right|yeah|yes|oh)\s)*(?:very good|good|great|nice|cool|perfect|awesome|sweet|got it|"
                 r"i see|makes sense|interesting|that'?s cool|that'?s great|good stuff)(?: (?:man|bro|dude|sir|then))?")
THANKS = re.compile(r"(?:(?:ok|okay|alright|great|cool|nice)\s)*(?:thanks|thank you|cheers)(?: (?:man|bro|dude|sir|a lot|very much))?")
# "What?", "Pardon?": say the last line again.
PARDON = re.compile(r"(?:sorry |wait )?(?:what|pardon|come again|say again|excuse me|i didn'?t (?:hear|catch) (?:that|you))(?: sir)?")
STARK = re.compile(r"\bstark\b.*\b(?:billion|lab|laboratory|money|rich)\b|\bbillion dollar (?:lab|laboratory|workshop)\b")


def words(text):
    return " ".join(re.sub(r"[^a-z0-9' ]+", " ", text.lower().replace("’", "'")).split())


def count_in(token):
    """'seven', '7' or '07' -> 7."""
    if not token:
        return None
    if token.isdigit():
        value = int(token)
    else:
        value = NUMBERS.get(token)
    return value if value and 1 < value < 100 else None


class Banter:
    def __init__(self, name=None):
        self.name = (name or "").strip() or None
        self.used = set()
        self.bounces = None             # a bounce count the scope measured, when it has one
        self.scene = None               # "led" or "button", once a scene's opening line has been heard
        self.leds = 12                  # LEDs in the ring; half of them are lit at any moment
        self.led_hz = Decimal(1000)     # the WaveGen frequency driving the ring, kept current by the desk
        self.doubts = 0

    def match(self, text, recent=(), peek=False):
        """The scripted line for this utterance, or None. recent: the last few transcript texts, any speaker."""
        w = words(restated(text))
        if not w:
            return None
        led, button = self.scenes(recent)
        beat = self._led(w, led) or self._match(w, button)
        if beat and not peek:
            self.used.add(beat.text)
            self.scene = beat.scene or self.scene
        return beat

    def scenes(self, recent=()):
        """(led, button): which scene the conversation is in, from the scene heard so far or recent words."""
        heard = " ".join(words(line) for line in recent)
        led = self.scene == "led" or (self.scene is None and bool(LED.search(heard)))
        button = self.scene == "button" or (self.scene is None and not led and bool(BUTTON.search(heard)))
        return led, button

    def explanation(self):
        hz = Decimal(self.led_hz)
        times = {1: "once", 2: "twice", 1000: "a thousand times"}.get(int(hz) if hz == int(hz) else None, f"{plain(hz)} times")
        text = (f"Well, the current flowing through the circuit isn't steady. It flows one way and lights {self.half()} of "
                f"them, then turns around and lights the other {self.half()}, {times} a second. "
                f"Your eyes blend them into {self.total()}.")
        return Beat(text, "thoughtful", ((text.index("It flows"), "focused"),))

    def fallback(self, text, recent=()):
        """An in-character answer for an off-script line the router couldn't place."""
        w = words(restated(text))
        led, button = self.scenes(recent)
        if led and DOUBT.search(w):
            line = DOUBT_LINES[self.doubts % len(DOUBT_LINES)]
            self.doubts += 1
            return Beat(line.format(half=self.half(), half_cap=self.half().capitalize()), "unimpressed")
        if led or button:
            return Beat("I'm not sure I follow, sir.", "curious")
        return None

    def brief(self, recent=(), hz=None, showing="the orb"):
        """The director's notes for the router: the script as a guide, the scene's facts and how he plays them.

        hz: the WaveGen frequency when it drives the ring. showing: what the scope has on screen.
        """
        name = self.name or "sir"
        notes = [
            "This is a filmed demo. The lines below are the script; use them as a guide to tone, not lines to recite. "
            "The person may go off script, reword lines or interrupt: answer naturally, in character, in one or two "
            "short sentences.",
            f"General lines: 'You there?' -> 'Of course, Mr. Sta... ahem. {name}.' 'It's a bit funny' -> 'Funny? I live "
            "inside the scope. I don't find that particularly funny, sir.' 'At least this one shows up to lab "
            "sessions' -> 'And occasionally does all the work.' 'Pretend to be impressed' -> 'My apologies, sir. I'm "
            "still adjusting to the change in management.' 'Tony Stark had a billion-dollar laboratory' -> 'He had a cave, sir.'",
        ]
        led, button = self.scenes(recent)
        if led:
            facts = (f"The scene: a ring of {self.total()} LEDs, two groups of {self.half()} wired in opposite directions. "
                     "The scope's built-in wavegen drives the ring with a square wave")
            if hz:
                half_period = spoken_reading(1 / (2 * Decimal(hz)), "seconds")
                facts += f" at {spoken_reading(Decimal(hz), 'hertz')}, so the current reverses every {half_period}"
            facts += (f". One group lights, then the other: at any instant only {self.half()} are lit. Fast, the eye blends "
                      f"them and sees all {self.total()}; at one hertz you can watch the halves take turns. Scope channel 3 "
                      "shows the drive and channel 4 the current through one resistor. 'Show me' puts them on screen; "
                      f"'bring the orb back' returns the orb. Right now the scope shows {showing}.")
            notes += [facts,
                      "How he plays it: he is right and knows it. Calm, certain, dry. He never apologises for the facts, never "
                      "says he can't verify them, never caves. If the person doubts him, he restates it more simply or offers "
                      "to show it on the scope. He explains only when asked.",
                      f"Scene lines: 'How many LEDs are on?' -> '{self.half().capitalize()}, sir.' 'Six?' -> 'Correct.' "
                      f"'I can see twelve' -> 'There are {self.total()} LEDs. Only {self.half()} are illuminated at any given "
                      "moment.' 'Are you questioning my ability to count?' -> 'Your ability to perceive individual "
                      f"milliseconds, actually.' 'Looks like an arc reactor' -> 'It's {self.total()} LEDs, sir.'"]
        elif button:
            notes += ["The scene: a push button drives a counter, and one press counts several times. The contacts bounce "
                      "for a few hundred microseconds and the counter counts every bounce. The fix is the debounced input. "
                      "He is right about this and stays calm and certain.",
                      "Scene lines: 'Every time I press it, it should count once' -> 'That's the theory, sir.' 'It says "
                      "seven' -> 'Impressive, sir. Seven counts in a single press.' 'Who's gonna notice?' -> 'You bought me "
                      "specifically to notice.' 'How do we fix it?' -> 'Try the debounced input.'"]
        return " ".join(notes)

    def reveal(self, recent=(), hz=None):
        """What to say as the orb steps back to show the probes. hz: the WaveGen frequency when it drives the ring."""
        heard = " ".join(words(line) for line in recent)
        if hz and (self.scene == "led" or (self.scene is None and LED.search(heard))):
            return Beat(f"The current reverses direction every {spoken_reading(1 / (2 * Decimal(hz)), 'seconds')}.", "pleased")
        if self.scene == "button" or (self.scene is None and BUTTON.search(heard)):
            return Beat("Mechanical contact bounce, sir.", "pleased")
        return None

    def overrides(self, text):
        """A line that parses as a command but is a reply in this scene: "Six?" right after "Six, sir." is not 6 volts."""
        return self.scene == "led" and bool(SIX.fullmatch(words(text)))

    def half(self):
        return SPOKEN.get(self.leds // 2, str(self.leds // 2))

    def total(self):
        return SPOKEN.get(self.leds, str(self.leds))

    def _led(self, w, led):
        """The LED ring scene."""
        ask = HOW_MANY.search(w)
        if ask:
            count = count_in(ask["n"])
            if count and count % 2 == 0:
                self.leds = count
            return Beat(f"{self.half().capitalize()}, sir.", "focused", scene="led")
        if COUNTING.search(w):
            return Beat("Your ability to perceive individual milliseconds, actually.", "wry")
        if ARC.search(w):
            return Beat(f"It's {self.total()} LEDs, sir.", "unimpressed", scene="led")
        if not led:
            return None
        if SIX.fullmatch(w):
            return Beat("Correct.", "deadpan")
        if WHY.search(w) or EXPLAIN.fullmatch(w) or re.search(r"\bexplain\b", w):
            return self.explanation()
        if SEE_ALL.search(w):
            return Beat(f"There are {self.total()} LEDs. Only {self.half()} are illuminated at any given moment.", "focused")
        if OH.fullmatch(w):
            return Beat("", "pleased", action="orb_return")         # the ring says it; he doesn't need to
        if NOW_TWELVE.search(w):
            return Beat("", "deadpan")
        return None

    def _match(self, w, button):
        if RESUME.fullmatch(w):
            return Beat("", "thoughtful", action="resume")          # the desk picks up the line that was cut off
        if NEXT_VOICE.fullmatch(w):
            return Beat("How's this, sir? This one is called {name}.", "warm", action="next_voice")
        if YOU_THERE.fullmatch(w):
            if self.slip_used():
                return Beat("Always, sir.", "warm", action="orb_appear")
            name = self.name or "Sir"
            text = f"Of course, Mr. Sta— ahem. {name}."          # he catches himself; the voice clears its throat
            return Beat(text, "warm", ((text.index("ahem"), "awkward"),), action="orb_appear")
        if FUNNY.search(w):
            text = "Funny? I live inside the scope. I don't find that particularly funny, sir."
            return Beat(text, "curious", ((text.index("I live"), "unimpressed"),))
        if SHOWS_UP.search(w):
            return Beat("And occasionally does all the work.", "wry")
        if NARRATION.search(w):
            return Beat("", "neutral")
        if TALKED.search(w):
            return Beat("", "awkward")                              # a look, not a line
        if IN_CHARGE.search(w):
            return Beat("A considerable change of scenery, sir.", "unimpressed")
        if SMART.search(w):
            return Beat("", "focused")
        if THEORY.search(w):
            return Beat("That's the theory, sir.", "wry", scene="button")
        if ONCE.search(w):
            text = ("Well, if you'd allow me to explain. A mechanical button doesn't close cleanly. Its contacts bounce "
                    "for a few hundred microseconds, and your counter counts every bounce.")
            return Beat(text, "wry", ((text.index("A mechanical"), "thoughtful"),))
        if NOTICE.search(w):
            return Beat("You bought me specifically to notice.", "pleased", action="orb_return")
        if button and FIX.search(w):
            return Beat("Try the debounced input.", "focused")
        if IMPRESSED.search(w):
            text = "My apologies, sir. I'm still adjusting to the change in management."
            return Beat(text, "awkward", ((text.index("I'm still"), "unimpressed"),))
        if STARK.search(w):
            return Beat("He had a cave, sir.", "deadpan")
        if button:
            said = SAYS.search(w) or WHAT.fullmatch(w)
            if said:
                count = count_in(said["n"]) or self.bounces
                amount = SPOKEN.get(count, str(count)).capitalize() if count else "Several"
                return Beat(f"Impressive, sir. {amount} counts in a single press.", "wry")
            if THERE.fullmatch(w):
                return Beat("Indeed, sir.", "deadpan")
        if FAIR.fullmatch(w) or NOD.fullmatch(w):
            return Beat("", "pleased")
        if THANKS.fullmatch(w):
            return Beat("My pleasure, sir.", "warm")
        if PARDON.fullmatch(w):
            return Beat("", "curious", action="repeat")             # the desk says the last line again
        return None

    def slip_used(self):
        return any(text.startswith("Of course, Mr. Sta") for text in self.used)
