# Bench Partner for Mac

Voice control for your electronics bench. Your Mac runs the bridge. The bridge talks to GPT-Live over the internet and to your instruments over USB. You talk to it through the Mac's microphone and speakers, or through an M5Stack CoreS3.

Everything lives in this one folder: the bridge, the browser console, the CoreS3 firmware, the CoreS3 relay, your USB settings (`bench.usb.toml`) and the logs. Your settings and logs are ignored by git, so serial numbers and voice transcripts stay on your Mac.

## Start

1. Plug the instruments into the Mac over USB. A powered hub is fine.
2. Double-click **Start Bench Partner.command**. Paste your OpenAI API key at the hidden prompt and press Enter. No key? Press Enter alone: the bench still works with typed commands. Keep the Terminal window open.
3. Open [http://127.0.0.1:3000](http://127.0.0.1:3000), tap the orb and allow microphone access.

The console page:

- **The orb** starts and stops voice.
- **The command box** under it takes typed commands while voice is off, like "set the supply to 3.3 volts" or "read the multimeter".
- **Confirm / Cancel** appear under every instrument change, with the exact readback and a countdown. Confirm ignores clicks in the first 0.6 s. You can also say "yes" once the spoken readback has finished.
- **Output off** at the top right turns the supply off right away, at any time.

Press **Control+C** in that window to stop the bridge. Stopping leaves every instrument in its current state.

**New Mac?** The launcher needs Python 3.11 or newer and libusb. With Homebrew: `brew install python@3.13 libusb`. Then open the launcher again. It builds `.venv` on the first run.

**No hardware?** Run `./.venv/bin/python -m bench serve` for simulated instruments.

**Check your key** before a demo: `./.venv/bin/python -m bench check-api --ask-api-key`. It opens a voice session, speaks a test phrase and transcribes it back.
To test the whole voice loop without speaking, run `tools/voice_smoke.py` against a running bridge. It plays synthesized commands into the bridge like a microphone (see the top of the file).

## Use the CoreS3 instead of the Mac microphone (optional)

The CoreS3 becomes the bench microphone, speaker and touchscreen. The API key stays on the Mac.

1. Plug the CoreS3 into the Mac with a **USB-C data cable**. Charge-only cables show nothing.
2. First time only: double-click **Flash CoreS3.command**. It writes `firmware/prebuilt/BenchTerminal.cores3.bin`. The screen then says **Connect USB bridge**.
3. Start Bench Partner as above. If the browser microphone is on, tap the orb to stop it.
4. Double-click **Start CoreS3 Relay.command**. The CoreS3 says **Listening**.

What the screen shows:

- **Status screen.** An orb that stretches while it hears you, folds in while it checks a command, and turns warm while it speaks. Under it: the supply setpoint, the last measured current and the output state. Buttons: **Interrupt** stops the current reply. **Output off** turns the supply off right away.
- **Confirm screen.** Any instrument change shows the exact readback with a countdown. Tap **Confirm** to apply exactly that, or **Cancel**. **OFF** in the corner turns the supply off. You can also say "yes" once the spoken readback has finished. Confirm ignores taps in the first 0.6 s so a resting finger can't approve by accident.

Tips:

- Speak close to the CoreS3 in a quiet room. It uses Espressif echo cancellation against its own speaker. If playback drowns you out, tap **Interrupt**.
- If it triggers on noise or misses quiet speech, set `BENCH_VAD_RMS` before starting the bridge (default 600).
- To rebuild the firmware from source: `firmware/flash-cores3.sh --build`. It uses arduino-cli with the esp32 core and keeps its own M5Unified/M5GFX 0.3.1 in `firmware/.libs`, so your other sketches keep their library versions.
- To run the relay by hand: `./.venv/bin/python -m bench.m5 --list`, then `./.venv/bin/python -m bench.m5 --port /dev/cu.usbmodemXXXX`.

## Try it

- Ask **"What instruments do you see?"** **Bench details → Instruments** shows each model, its connection and what it can read.
- Ask **"Can you use the waveform generator?"**, then **"Set its frequency to one kilohertz."** Listen for the exact channel and frequency, then confirm.
- Unplug the multimeter and ask **"What disconnected?"** Plug it back in and ask **"What can the new tool do?"** Discovery keeps running during the voice session.
- Power-supply shot: say **"Set five volts and turn on output"**. Check the current limit, then confirm. Then say **"Drop it to three point three, sorry, three volts."** After you confirm, **Bench details → Activity → Writes only** shows `VOLT 3.00`. **"Output off"** turns the supply off.

Start every new circuit with the output off and the current limit set for the load. The bridge checks each confirmed write against the instrument's readback. If a supply or generator write fails, it turns that output off and locks further writes to that instrument. If the USB link drops, use the instrument's front-panel controls.

## How it understands you

Talk normally. "Power supply, three volts", "gimme 2.5 on the supply", "bump it to 4.5", "kill the output", "is the supply on?" and "what's the meter showing" all work. Common mishearings are fixed: "gemm" or "DMN" means the multimeter, "skull" means the scope.

It remembers the last few lines. If it asks "Which instrument?", just answer "the DMM" or "the power supply" and it finishes your earlier request. After "power supply on", a voltage on its own means "turn on at that voltage".

Every supply, generator and meter change is still read back and waits for your yes (or **Confirm**). Readings happen right away. "Output off" is always instant. "Wait", "hold on" or "don't…" cancels and changes nothing.

Scope changes only change what the scope shows, so they run right away and say what the scope accepted. Autoscale, Default Setup and the generator-to-scope trigger setup ask first.

### Several steps at once

Ask for a goal, not just one setting. "Make it a 2 kilohertz square wave and turn it on", "set the supply to 3.3 volts and tell me the current", "show me the signal properly".

The language model sees the live bench (settings, outputs, scope readings) and returns a short plan of up to 6 commands. The bridge checks every step with the same rules as a spoken command. Then:

- A plan that only reads or changes the scope runs right away.
- A plan that changes the supply, generator or meter is read back as a whole, with the signal the generator will put out, and waits for one yes.
- Each step still reads back from the instrument. If one fails, the rest stop and you hear what ran and what didn't. A failed reading doesn't stop the plan.

Some rules the plan can't get around:

- Supply and generator values must be numbers you said. "Give it some juice" gets a question, not a guess.
- The model can choose scope settings itself, such as volts per division to fit a signal.
- If the generator is on, a settings change becomes "off, change, back on", even for a single command like "change it to 5 kHz".
- The supply is never turned back on unless you ask. For 12 volts or more it must be off to change, and it stays off.

After a confirmed change, the bridge takes a quick look. It tells you if the supply is at its current limit or a scope trace runs off the screen. Then "fix it" lets the model rescale the scope.

Plans need the router model (`OPENAI_BENCH_ROUTER_MODEL`, on by default). With it off, single commands still work. For a smarter but slower planner, set `OPENAI_BENCH_ROUTER_EFFORT=low`.

## The scope by voice

Talk to the MSO-X like its front panel. A few examples:

- Trigger: "trigger on channel 2", "trigger level 500 millivolts", "falling edge", "normal trigger mode", "use external trigger", "turn on noise reject", "force trigger".
- Channels: "turn on channel 2", "channel 1 to 200 millivolts per division", "AC coupling on channel 1", "probe 10x on channel 1", "offset minus 1 volt", "bandwidth limit on".
- Time: "2 milliseconds per division", "horizontal position 1 millisecond", "roll mode", "zoom in".
- Acquire and math: "turn on averaging", "averages to 64", "peak detect", "show the FFT", "math subtract", "turn off math".
- Actions: "run", "stop", "single shot", "autoscale", "default setup", "clear measurements".
- Measurements: "what's the rise time on channel 1", "peak to peak on channel 2", "phase between channel 1 and channel 2", "add a duty cycle measurement", "what are the scope settings".

Once you've talked about the scope, you can drop the word "scope": "stop", "turn on channel 3".

### Trigger the scope from the generator

1. Connect a BNC cable from the generator's rear **Sync** connector to the scope's **EXT TRIG** input.
2. Say "trigger the scope from the generator" and confirm.

That turns on the generator's sync output for channel 1, sets the scope's EXT TRIG input to 1:1 (a plain BNC cable), and sets an edge trigger on the external input, rising, at 1.4 volts. The scope then locks to the generator even when the signal on the probe is small or noisy. "Turn off generator sync" undoes the generator side.

## The generator by voice

Beyond frequency, waveform, amplitude, offset and load:

- Shape: "set the waveform to pulse", "duty cycle 25 percent", "pulse width 10 microseconds", "ramp symmetry 50 percent", "channel 2 phase 90 degrees".
- Levels: "high level 3.3 volts", "low level 0 volts", "invert the polarity".
- Burst: "turn on burst", "burst count 5 cycles", "burst period 10 milliseconds", "gated burst mode".
- Sweep: "sweep start 100 hertz", "sweep stop 10 kilohertz", "sweep time 2 seconds", "logarithmic sweep", "turn on the sweep".
- Trigger: "set the generator trigger source to manual", then "fire a burst" or "trigger the generator".

Each one is read back and waits for your yes, like every generator change. If the output is on, the plan turns it off, changes the setting, and turns it back on.

## Scope and generator together

First tell the bench what's cabled where. It remembers this in `logs/wiring.json`:

- "the generator goes to channel 1", "the sync is wired to ext trig", "channel 2 is my filter output", "the supply is on channel 3".
- "what's wired where", "channel 3 is empty", "forget the wiring".

Then:

| Say | What happens |
| --- | --- |
| "show the generator on the scope" | Sets timebase, volts per division, offset and trigger from the generator's settings. Then it checks the amplitude the scope really sees and names a likely cause if it's off: a 10x probe setting on a BNC cable, a 50 ohm load setting into the scope's 1 megohm input, or something loading the output. If it doesn't know the wiring, it looks for the generator's frequency on the channels that are on, and remembers where it found it. |
| "trigger the scope from the generator", then "show the generator on the scope" | A rock-steady display locked to the Sync output. |
| "capture a burst" | With burst on and the output on: fits the scope, arms a single capture, fires one burst if the trigger source is manual, and reports it. |
| "measure the frequency response from 100 hertz to 100 kilohertz" | Needs a sine and the wiring for your circuit's output (and input, if you probe it). One readback, one yes. Steps the frequency, reads both channels, and saves a CSV in the run's captures folder. It tells you the gain at both ends, the minus 3 dB point, the slope and the phase. The generator goes back to its old frequency and output state afterwards. |
| "show your orb on the scope" | Draws Bench Partner's turning orb on the scope in XY mode. Needs a two-channel generator, with generator 1 on scope channel 1 and generator 2 on scope channel 2 (BNC cables). One readback, one yes. Both channels get a 2-second looping waveform (60 frames of 3,000 points, 1 Vpp into high impedance), sync goes off, both outputs turn on, and the scope goes to XY at 125 mV per division. "Stop the orb" turns both outputs off at once, then puts back the generator and scope settings from before. `previews/scope-orb.gif` shows what it should look like. While it's up, the orb follows the voice like the console orb: it swells with speech, squashes while thinking, and leans with the mood (the console sends its phase and voice level 20 times a second; the bridge changes the generator's amplitude and offset with the range held, so no relay clicks). With `[scope_orb] home = true` in `bench.usb.toml` and both cables noted in the wiring, the orb goes on the scope at startup without asking, and a restarted bridge picks up an orb the generator is still playing. With `home = "cue"` instead, startup loads the drawing with both outputs off and leaves the scope on its normal screen; "You there?" turns the outputs on and switches to XY, so the orb grows out of a point as he answers (a few writes, no wait). If the generator was used for something else in between, the cue loads it again first, which takes a few seconds. After the cue it behaves like `home = true`. Any other generator or scope command makes it step aside until you ask for it again. |

## Instruments

`--usb` mode reads `bench.usb.toml`. To make yours, copy `bench.usb.example.toml` to `bench.usb.toml` and fill in your serial numbers. Without that file the bridge looks for USB instruments by itself. Each entry is tied to one physical unit by its serial number:

| Instrument | Connection | What works |
| --- | --- | --- |
| Keysight E36104A supply | USB | Voltage, current limit, output on/off, measured voltage and current. Setpoints 0–35 V (`max_volts`). Below 12 V the voltage can change while the output is on; at 12 V or more, turn the output off first (`live_change_max_volts`). Turn-on limit 1–50 mA (`current_limit`). |
| Keysight 33522B generator | USB | Shape (sine, square, triangle, ramp), frequency, amplitude, offset, load, sync output, readback, native screenshot. "Turn on the generator" works with `allow_output = true` in `bench.usb.toml` (off in the example). Optional limits: `max_output_peak_volts` (default 10) and `max_output_hz` (default the model's top frequency). Setting changes need outputs off and a confirmation. |
| Keysight 34460A multimeter | USB | Reading in the current mode. Mode changes with `programming = true`. Current and resistance modes also need `allow_lead_sensitive_modes = true`. |
| Keysight MSO-X 2014A scope | USB | Every front-panel control above, measurements, and PNG screenshots. Other InfiniiVision models (DSO-X, MSO-X, EDUX) work too. Plug it in or out any time; the bridge picks it up within a few seconds. |
| Tektronix TDS 340 / 340A scope | GPIB (or RS-232) | Timebase, channel scale and coupling, trigger level, run/stop, measurements, native screenshot over GPIB. |
| Keysight U8031A supply | Front panel | Not programmable. Set it by hand. |

After you add or swap an instrument, run this with the bridge stopped:

```zsh
./.venv/bin/python -m bench instruments --identify --backend @py
```

Copy the printed VISA address, model and serial into `bench.usb.toml`. `bench.local.example.toml` shows every option, including GPIB and RS-232 scopes. To use a different file: `./.venv/bin/python -m bench serve --hardware my-bench.toml --ask-api-key`.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Voice won't start | Stop the bridge, run `./.venv/bin/python -m bench check-api --ask-api-key`. It needs access to GPT-Live-1.1, `gpt-4o-mini-tts` and `gpt-4o-mini-transcribe`. If your project only has voice and audio access, set `OPENAI_BENCH_ROUTER_MODEL=off`. |
| "USB discovery needs libusb" | `brew install libusb`, then restart. |
| An instrument shows offline | Check its USB cable, then run the identify command above and compare serials. Some USB cables carry power only: if one instrument works on a cable and another doesn't, swap that cable out. |
| The orb's moods on the scope | Silent, it rests in the middle and breathes. Talking, it roams the screen and swells with each syllable. Each mood moves its own way: a hop when pleased, a jelly wobble when amused, a stammer and freeze when awkward, a slow flat drift when unimpressed, near stillness when deadpan, deep slow breathing while a change waits for its yes, and a flinch when you cut it off. `previews/scope-orb-moods.gif` shows them. "Show me" or "zoom in" shrinks it to a point and shows scope channels 3 and 4 (200 µs a division, normal trigger, so the last button press stays on screen); "bring the orb back" or "show your orb" brings it back without a new yes. Screenshots and readings don't disturb it. |
| The LED ring scene | The scope's own WaveGen drives a ring of twelve LEDs: two groups of six wired in opposite directions on a 5 Vpp square wave, so at 1 kHz all twelve look lit. Wiring: WaveGen GEN OUT red to the left outer rail, black to the right outer rail; scope channel 3 at A4 (the drive), channel 4 at H5 (across one resistor), both probe grounds on the right rail. Say "light the LED ring" to set it up (readback, then yes). In the scene, "How many of these LEDs are on?" gets "Six, sir."; "show me" shrinks the orb and shows channels 3 and 4, triggered on the WaveGen with two cycles on screen; "slow it down to 1 hertz" reads back "1 hertz. Confirm?" and, after the yes, the scope rolls at 500 ms a division so you see the halves take turns. "Oh." brings the orb back. Other WaveGen phrases: "set the wavegen to 1 kilohertz", "set the wavegen amplitude to 5 volts", "turn off the wavegen" (instant), "read the wavegen". Every WaveGen change except off waits for a yes. |
| Scripted silences | Some script lines get no answer on purpose ("We've talked about this.", "Fair enough.", lines said to the camera, "Oh, so now it's twelve?", "Okay, very good."). The orb shows the mood and nothing is spoken. A sentence cut off mid-way ("Set…") also gets silence: he waits for the rest. |
| Going off script | The script is a guide, not a cage. Script lines match loosely ("Why?", "I said, why is that?", "Right now I see all of them light up"). Anything else goes to the router with the scene's facts and the script's lines for tone (`Banter.brief`), so he answers in character and stands by the physics instead of apologising. Without a key he still won't cave ("Quite sure, sir. Only six at any given moment."). "Continue" or "you were saying?" picks up a line you cut off; "What?" repeats his last line. "Stop." on its own means stop talking, never turn something off. "I said…", "No, …" and stutters in front of a request are ignored. While the WaveGen drives the ring (and the 33522B draws the orb), "set the frequency to 1 hertz" means the WaveGen unless you name the generator's channel. "…sorry, to one hertz" said over a readback replaces its number. A second "yes" while a change is still loading hears how it went; "OK" after it is just a nod. |
| The voice and the jokes | A charismatic, dry, polite lab assistant with a British accent (voice `ballad` by default). Say "try another voice" to hear the others one by one (ballad, fable, onyx, ash, echo, cedar), all in the same British manner; the last one you hear is kept in `logs/voice.json`. `OPENAI_READBACK_VOICE` and `OPENAI_READBACK_STYLE` override both. Your name goes under `[persona]` in `bench.usb.toml`. The demo video's lines get their scripted answers (`bench/banter.py`), including the opening slip "Of course, Mr. Sta— ahem. Enes." (the speech voice is told to break off and clear its throat); with a key, other small talk gets one short in-character line that never claims a reading or a change. `BENCH_PERSONA=plain` turns it all off. |
| A confirmation dropped | Check the voice log for `speech.interrupted` with `queued_samples` at the readback cap (now 40 seconds). Short noise while a change waits for its yes ("Going.", "Power.") is ignored; "yes, do that", "okay" and "alright" count as a yes. |
| The orb is a flat line | One axis has no signal. A horizontal line means nothing reaches scope channel 2; a vertical one, channel 1. |
| The scope shows 10 times too much | Its channel probe setting is 10:1 but you're on a BNC cable. Say "set channel 1 probe to 1". "Show the generator on the scope" spots this. |
| "No CoreS3 found" | Use a data cable. If it still doesn't appear, hold the reset button for 3 s until the green LED blinks, then flash again. |
| "CoreS3 handshake failed" | The board runs other firmware. Open **Flash CoreS3.command**. Close the relay and any serial monitor first. |
| Choosing the microphone | The Microphone menu under the orb lists your inputs (names show after the browser has mic permission once). The choice is kept in this browser. Change it while voice is on and it switches straight away, no restart. If the chosen mic is unplugged, voice uses the system default until it comes back. The CoreS3 relay always uses its own mic. |
| "Another device is using voice" | Tap the browser orb to stop the browser microphone, then start the relay again. |
| Anything odd during a session | **Bench details → Activity → Download diagnostics**. The ZIP has the recognized text, exact readbacks, speech timing and instrument traffic. It has no microphone recordings. |

Set `BENCH_PERSONA=plain` for straight replies without the dry jokes.

## What's in this folder

| Path | What it is |
| --- | --- |
| `Start Bench Partner.command` | Sets up `.venv` and starts the bridge in USB mode |
| `Start CoreS3 Relay.command` | Connects a plugged-in CoreS3 to the running bridge |
| `Flash CoreS3.command`, `firmware/` | CoreS3 firmware: source, prebuilt image, flash script |
| `bench/` | The bridge (Python). `bench/m5.py` is the CoreS3 relay |
| `web/` | The browser console |
| `bench.usb.example.toml` | Copy to `bench.usb.toml` and fill in your instruments |
| `logs/` | Instrument journal and voice log for each run |
| `tests/` | `./.venv/bin/python -m unittest discover -s tests -v` |

The tests cover the extra generator settings, wiring notes, scope fitting with mismatch checks, burst capture, a simulated filter's frequency response, multi-step plans (one readback, one yes, step checks, the off-change-on rule), the clipping and current-limit check, one-use approvals, corrected values, front-panel drift, failed-write recovery, the GPT-Live event contract, natural-language routing, simulated multi-instrument control, native screenshots with mocked VISA devices, and the CoreS3 relay end to end against the real bridge with a fake CoreS3. Room acoustics, your instruments' firmware replies and the CoreS3 hardware itself still need a bench test.

[GPT-Live-1.1](https://developers.openai.com/api/docs/models/gpt-live-1.1) · [CoreS3](https://docs.m5stack.com/en/core/CoreS3) · [E36104A](https://www.keysight.com/us/en/product/E36104A/dc-power-supply-35v-1a-35w.html) · [33522B](https://www.keysight.com/us/en/product/33522B/waveform-generator-30-mhz-2-channel-with-arb.html) · [TDS 340 manuals](https://w140.com/tekwiki/wiki/TDS340)

## License

MIT, see [LICENSE](LICENSE). Two parts keep their own licenses: the CoreS3 audio setup adapted from M5Unified (MIT, [LICENSE.M5Unified](firmware/BenchTerminal/LICENSE.M5Unified)) and the Space Grotesk font (SIL Open Font License, [OFL.txt](web/fonts/OFL.txt)).
