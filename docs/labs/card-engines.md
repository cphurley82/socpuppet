# Lab: a card of several engines 🧪

Have two programs run on one AI accelerator card at the same moment, an engine to each; have a third ask for an engine when there is none left; then have one engine fail, and read how the card says which. A card that one neural network does not fill is a card half wasted, so a server puts several on it, and its software has to say which has what. Each step is a command and a few things to look at; the why is a link away. Plan on twenty minutes.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program that the card's own CPU runs is its **firmware**.
- An **engine** is the part of the card that does the arithmetic. A card for a data centre has several, and each does one thing at a time.
- A **program**, in this lab, is what a user of the card gives it to run: a list of steps on numbers. The user **loads** it once, and then **runs** it as often as it likes.
- To **activate** a loaded program is to have the card set an engine aside for it. What the user gets back is an **activation**, and runs are sent to that. To **deactivate** it gives the engine back, and the program stays loaded.
- An engine is **idle** when no activation has it and no run is on it.
- The **users** are programs on the host that share the card, spam, eggs and ham, each on a **channel** of its own, its own way to ask and be answered. 🧪 [The channels lab](channels.md) is about those, and comes before this one.

```mermaid
flowchart LR
    spam["🧵 spam"] -- "its activation" --> e0["🎭 engine 0<br/>spam's"]
    eggs["🧵 eggs"] -- "its activation" --> e1["🎭 engine 1<br/>eggs's"]
    ham["🧵 ham"] -- "activate?" --> no["NO_ENGINE:<br/>there is none idle"]

    classDef taken fill:#dcfce7,stroke:#16a34a,color:#111
    classDef refused fill:#fee2e2,stroke:#dc2626,color:#111
    class e0,e1 taken
    class no refused
```

How to read it: the users are on the left, and what each has of the card is on the right. The card has two engines, and spam and eggs asked first. ham is told no at once, and is not kept waiting.

Every command is run from the top of a checkout. 🎭 Steps 2 and 3 run on a stand-in (a simplified model that holds a block's place): a Python script plays the card's firmware, so they need nothing built but the simulator. Each takes under a second on a 24-core Intel desktop. Step 4 has the tests, which run the real firmware too, step 5 has 🐧 Linux as the host, and step 6 has PyTorch and vLLM.

⚠️ The engines are stand-ins too, and do their arithmetic in no simulated time at all. Only a step that waits for another card takes any. So spam's program has such a step, or there would be nothing to see: two runs that take no time are never under way together.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. An engine each

```sh
PYTHONPATH=python uv run python examples/card_engines.py
```

The script, `examples/card_engines.py`, plays the host. The card is described with `engines=2`. spam's program waits for a word from another card and then adds 1, eggs's adds 10 and ham's 100. Each user loads its program and asks for an engine, with `spam.activate(...)`:

```text
1. Who has an engine
   The card has 2 engines, and 2 of them are idle.
   spam's program has engine 0.
   eggs's program has engine 1.
   The card has 2 engines, and 0 of them are idle.
   ham asks for one, and is told NoEngine:
     The accelerator card has no idle engine to set aside for the program
     (NO_ENGINE): each belongs to an activation, or is on a run of a
     program that has none. Such a run ends, so ask again in a while; or
     deactivate something. identify() says how many engines there are, and
     how many were idle when it was asked.
2. Two runs at once
     0.0 µs  spam's run is sent. It waits for the other card.
    10.0 µs  eggs has 0.5 + 10 = 10.5.
    20.0 µs  eggs has 1.5 + 10 = 11.5.
    30.0 µs  eggs has 2.5 + 10 = 12.5.
    30.0 µs  spam's run is still under way.
3. The word comes
    30.0 µs  The other card has sent it.
    40.0 µs  spam has 0.5 + 1 = 1.5.
   eggs deactivates its program. ham's has engine 1.
```

| Look at | What you are looking at |
|---|---|
| `2 engines, and 2 of them are idle` | The card's own answer to `card.identify()`, a request that asks it who it is. Both numbers are in it |
| `spam's program has engine 0` | The card chose which, and says so in its answer. Nobody can ask for one by number, and nobody needs to: they are all alike |
| `NoEngine` | The first thing that goes wrong. The card refused at once, with the status `NO_ENGINE`. It never keeps anybody waiting for an engine, since whoever has the last one may never give it back |
| `10.0 µs`, `20.0 µs` and `30.0 µs` | The simulated time since spam's run was sent. eggs ran its program three times meanwhile. On a card with one engine its first run would have waited behind spam's |
| `spam's run is still under way` | It had been sent first, and it ends last, when the word it waits for has come |
| `ham's has engine 1` | The engine eggs gave back. ham's program had been on the card since it was refused, so there was nothing to load again |

Things to try, each a change to one line of `examples/card_engines.py`. Guess what you will be told first. An error that nobody catches ends the script with Python's traceback, and its last line is the one to read:

- `engines=3`, one for everybody. The script counts on ham being refused, and says so.
- `engines=17`, one more than there can be.
- Take the line `yield from eggs.deactivate(eggss)` out of `an_engine_each`, and see what becomes of ham.

💡 A program need not be activated to be run. Without an engine of its own it borrows an idle one for each run, and waits for its turn if they are all busy. The channels lab's users do that ([runs that name no activation](../models/card-engines.md#runs-that-name-no-activation)).

## 3. An engine fails

```sh
PYTHONPATH=python uv run python examples/card_engines.py --scenario "an engine fails"
```

The card reports its errors, as 🧪 [the errors lab](card-errors.md) has it, and here there is one. spam's run waits as before. This time eggs's program has two steps, and the second asks for an operation that no engine has:

```text
spam's program has engine 0.
eggs's program has engine 1.
spam's run is sent. It waits for the other card.
eggs runs its program, and is told:
  The accelerator card answered request 3 (opcode 4) with status 7
  (ENGINE_FAULT), detail 1. What each status means is in
  docs/models/accelerator-card.md.
The card has said:
  error 1: ENGINE CONTAINED, step 1, hit channel 2, failed request 3 on engine 1
eggs loads a better one, which has engine 1: 0.5 + 10 = 10.5.
The word comes, and spam has 0.5 + 1 = 1.5.
```

| Look at | What you are looking at |
|---|---|
| `status 7 (ENGINE_FAULT), detail 1` | What eggs is told, and eggs alone. The detail is the step, counted from 0, so it was the second |
| `ENGINE CONTAINED` | The card's record of it, for whoever looks after the machine. The error arose in an engine, and one user's run is all that it cost |
| `hit channel 2, failed request 3 on engine 1` | Whose run it was, which of its requests, and which engine it was on. Three runs that fail on one engine and never on another say something about the engine |
| `which has engine 1`, and `10.5` | The engine is as good as new: it was the program that was wrong. eggs gives the engine back, loads another program, and is given the same engine |
| `spam has 0.5 + 1 = 1.5` | spam's run was under way through all of it, on engine 0, and noticed nothing |

🎓 Here the program is to blame, and that is the usual case. An engine that hangs or breaks down is another matter: the card then resets that engine alone, and the user restarts their work. `examples/card_crashes.py` shows it with 🎭 the stand-in for the firmware, as here ([the card's crashes](../models/card-crashes.md)). 🚧 The real firmware does not do it yet.

## 4. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_activations.py -q
uv run pytest tests/python/test_accelerator_engines_contract.py -q
uv run pytest tests/python/test_accelerator_engine_errors_contract.py -q
```

- The first is the runtime's side, the runtime being the library on the host that does the asking: who may use an activation, and what becomes of it at a reset.
- The second is what any firmware owes its host, asked of 🎭 the stand-in and of the real Zephyr firmware.
- The third is step 3 and its relatives: memory that goes bad and a link that goes down under one of several runs, on both firmwares.

What needs the real firmware is skipped, and says so, where that is neither built nor to be fetched.

## 5. Under Linux 🐧

On a real machine the card's driver, in the Linux kernel, stands between the users and the card. It keeps each user's activations apart, and it writes the card's errors in the kernel's log.

⚠️ This step needs the **guest**: a whole second computer with a Linux of its own, played by QEMU, an open emulator, with the simulated card in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds. The card's firmware is still the stand-in, so nothing else.

```sh
PYTHONPATH=python uv run python examples/card_engines_linux.py
```

It takes a second or two on a 24-core Intel desktop. After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. `do` carries out what is asked of the card, `waits` is a program that never ends, `adds_one` adds 1 to a number, `broken` has a step that no engine can do, and `half` is 0.5:

```text
>>> card = open_card("/dev/accel/accel0")
>>> spam, eggs, ham = [do(card.open_channel()) for user in range(3)]
>>> spams = do(spam.activate(do(spam.load(waits))))
>>> eggss = do(eggs.activate(do(eggs.load(adds_one))))
>>> spams.engines, eggss.engines
((0,), (1,))
>>> job = do(spam.execute(spams, bytes(16), 16))
>>> struct.unpack("<f", do(eggs.run(eggss, half, 4)))
(1.5,)
>>> do(spam.finished(job))
False
>>> hams = do(ham.load(adds_one))
>>> do(ham.activate(hams))
NoEngine: The accelerator card has no idle engine to set aside for the program (NO_ENGINE): each belongs to an activation, or is on a run of a program that has none. Such a run ends, so ask again in a while; or deactivate something. identify() says how many engines there are, and how many were idle when it was asked.
>>> do(spam.close())
>>> do(ham.activate(hams)).engines
(0,)
# dmesg -n 1
>>> do(eggs.deactivate(eggss))
>>> eggss = do(eggs.activate(do(eggs.load(broken))))
>>> do(eggs.run(eggss, bytes(16), 16))
AcceleratorError: The accelerator card answered request 7 (opcode 4) with status 7 (ENGINE_FAULT), detail 0. What each status means is in docs/models/accelerator-card.md.
# dmesg | grep -o "error [0-9].*"
error 1: ENGINE CONTAINED, step 0, hit channel 3, failed request 7 on engine 1
>>> do(eggs.deactivate(eggss))
>>> eggss = do(eggs.activate(do(eggs.load(adds_one))))
>>> struct.unpack("<f", do(eggs.run(eggss, half, 4)))
(1.5,)
```

| Look at | What you are looking at |
|---|---|
| `((0,), (1,))` | The engines that spam's activation and eggs's have. Each is a list of one: an activation has one engine today |
| `(1.5,)`, and then `False` | eggs has its answer, and spam's run has not finished. It never will |
| `NoEngine` | The same refusal as in step 2, and the same words. The card said it, and the driver passed it on |
| `do(spam.close())`, and `(0,)` | spam goes, with a run under way and nothing deactivated. The card stopped the run, and the engine is ham's. A program that is killed leaves no more behind than that |
| `dmesg -n 1` | It keeps the kernel's lines off this console. They are in its log all the same |
| `AcceleratorError: … ENGINE_FAULT` | Step 3 again: what eggs is told of its bad program |
| `error 1: ENGINE CONTAINED, … on engine 1` | The line in the kernel's log. eggs need not have told anybody: whoever looks after the machine finds it there, with the engine's number. eggs is on channel 3 here and was on 2 in step 3, because on Linux whoever opens the card has a channel too, and has the first |
| `(1.5,)`, at the end | The same engine, with a program that is right |

🧵 What runs in the guest is `tools/guest/look_at_the_engines.py`. [The driver's page](../models/card-linux-driver.md#an-engine-of-ones-own) has what else it promises.

## 6. Models with an engine each

Adding 1 was the rehearsal. The same two moves are under a server's real software, and each has its own page and its own steps:

- **A blade of four cards.** One model is split across all four cards and another is whole on one of them, with an engine each, and a card is reset under both. It needs the simulator alone: 🧪 [an engine for each of them](channels.md#an-engine-for-each-of-them), in the channels lab.
- **PyTorch.** `activates=True` has a model that PyTorch compiled ask for an engine of its own ([beside another model](../torch-backend.md#beside-another-model)). It needs PyTorch and a build with libvfio-user ([setup, steps 8 and 9](../setup.md#8-vfio-user-optional)):

  ```sh
  uv run pytest tests/python/test_torch_beside_another.py -q
  ```

- **vLLM**, the serving software that many real AI servers run, asks by itself on a card of several engines ([an engine of its own](../vllm-plugin.md#an-engine-of-its-own)). Each of its answers comes with a list, `programs`, one for each of its workers, and `engines` in it says which engine that worker's program has. Two vLLMs share a card in the guest, and one that finds no engine idle does not start: [two vLLMs on one card](../vllm-in-the-guest.md#two-vllms-on-one-card) has what they say, and [that page's start](../vllm-in-the-guest.md) what it needs, a bigger guest and 12 GiB of memory for it:

  ```sh
  uv run pytest tests/python/test_vllm_in_the_guest.py -k "TwoVllms" -rA
  ```

## Where next

- [The card's engines](../models/card-engines.md) is the page behind this lab: the words that the host and the card say to each other, in what order things happen, and what is not promised.
- [From Python](../models/card-engines.md#-from-python) has a program of your own to start from.
- 🧪 [A card says what went wrong inside it](card-errors.md) is the other kinds of error, and a card that dies of one.
