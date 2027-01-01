# Lab: several users share a card 🧪

Have two programs use one AI accelerator card at once, neither knowing of the other; then have one leave in the middle of its work, ask for what the card has no room for, and reset the card under both, and read what each is told. It is what a server's software has to get right, since a card costs too much to be kept for one program. Each step is a command and a few things to look at; the why is a link away. Plan on half an hour.

🌱 The words this lab leans on:

- The **card** is an AI accelerator, a small computer of its own that plugs into a bigger one, its **host**. The program that the card's own CPU runs is its **firmware**.
- A **program**, in this lab, is what a user of the card gives it to run: a list of steps on numbers, and how much of the card's memory it needs. The user **loads** it once, is given a **handle**, a number to name it by, and then **runs** it as often as it likes.
- A **channel** is a way to ask the card for things and to be answered. It has two queues in the host's memory, called **rings**, one for what is asked and one for the answers.
- An **interrupt** is how the card tells the host "look now, there is an answer". It has a number, and each channel has a number of its own.
- Every card has one **control channel**, number 0. A card may have up to 15 **data channels** beside it, numbered from 1, and each is for one **user**: one of the programs on the host that share the card. The users here are called spam, eggs and ham.

```mermaid
flowchart LR
    subgraph host["the host"]
        direction TB
        own["🧵 card, an sp.Card<br/>what is about the whole card"]
        spam["spam, an sp.CardChannel"]
        eggs["eggs, an sp.CardChannel"]
    end
    subgraph card["the card, with two data channels"]
        direction TB
        c0["channel 0: the control channel"]
        c1["channel 1: a data channel"]
        c2["channel 2: a data channel"]
        fw["the firmware: takes one request<br/>from each channel in turn"]
        eng["🎭 the tensor engine: does one run at a time"]
        c0 & c1 & c2 --> fw --> eng
    end
    own <-- "interrupt 0" --> c0
    spam <-- "interrupt 1" --> c1
    eggs <-- "interrupt 2" --> c2
```

How to read it: an arrow between the host and the card is a channel, requests one way and answers the other, and it is one user's alone. The users meet at the firmware. There is one **tensor engine**, the part that does the arithmetic, so it is the asking that happens at once: the runs themselves take turns.

Every command is run from the top of a checkout. 🎭 Steps 2 to 6 run on a stand-in (a simplified model that holds a block's place): a Python script plays the card's firmware, so they need nothing built but the simulator. Step 7 has the tests, which run the real firmware too, and steps 8 and 9 have 🐧 Linux as the host. Each run of steps 2 to 6 takes under a second on a 24-core Intel desktop.

## 1. Before you start

```sh
uv run cmake --preset dev && uv run cmake --build --preset dev   # the simulator
```

That is all: the first time it takes a few minutes ([setup.md](../setup.md) has what a bare machine needs first).

## 2. Two users at once

```sh
PYTHONPATH=python uv run python examples/card_users.py
```

The script, `examples/card_users.py`, plays the host. It gives each user a channel with `card.open_channel()`. Then spam loads a program that adds 1 and eggs loads one that adds 10, and both run them on the same number, 0.5:

```text
the host asks the card who it is, and interrupt [0] comes.
spam asks the card who it is, and interrupt [1] comes.
eggs asks the card who it is, and interrupt [2] comes.
eggs is answered: 10.5
spam is answered: 1.5
spam tries to run eggs's program:
  ValueError:
    This is of another user of the card. A program belongs to the channel it
    was loaded on, or to the card itself, and so do its handle and its runs:
    use them there, or load the program here too.
```

| Look at | What you are looking at |
|---|---|
| `interrupt [0]`, `[1]` and `[2]` | Which numbers the host was sent while the user asked one small question. The host itself asks on the control channel, `card` in the script, so it has 0. Nobody is woken for an answer that is somebody else's |
| `eggs is answered` first | Both runs were sent before either answer was waited for, and eggs happens to ask for its answer first. spam's was ready and waiting in spam's own ring |
| `10.5` and `1.5` | The same number went in, and each user's own program was run on it |
| `ValueError`, `This is of another user of the card` | The first thing broken on purpose. spam got hold of eggs's handle, and the 🧵 **runtime**, the library on the host that does the asking, refused it before the card heard of it. Had it been sent, the card would have refused it too: a program belongs to the channel it was loaded on |

Things to try, each a change to one line of `examples/card_users.py`. Guess what you will be told first. An error of the runtime's that nobody catches ends the script with Python's traceback, and its last line is the one to read:

- `DATA_CHANNELS = 0`, a card with its control channel alone.
- `DATA_CHANNELS = 16`, one more than there can be.
- In `two_users`, have spam wait for eggs's run, and not run eggs's program: `spam.wait(eggss)` in place of `spam.run(adds_ten, HALF, FLOAT)`.

## 3. A user leaves in the middle of a run

```sh
PYTHONPATH=python uv run python examples/card_users.py --scenario "a user leaves"
```

eggs starts a run that will never end, and spam's next run is stuck behind it. Then eggs gives its channel back, with `eggs.close()`:

```text
spam has a program: 1 on the card, in 176 bytes of it.
eggs asks the card who it is, and interrupt [2] comes.
and eggs has one: 2 on the card, in 352 bytes of it.
ham wants a channel too:
  NoChannel:
    The card's data channels, 2 in all, are each in use. Close one, or
    describe the card with more of them (accelerator(channels=3)).
eggs has a run that never ends, with spam's behind it. eggs goes.
spam is answered: 1.5
eggs has gone: 1 on the card, in 176 bytes of it.
ham asks the card who it is, and interrupt [2] comes.
```

| Look at | What you are looking at |
|---|---|
| `NoChannel`, for ham | The second thing broken: three users and two channels. The error says what to do |
| `1.5`, after `eggs goes` | Closing a channel stops the runs that were sent on it, and those alone. The engine is free, and spam's run goes ahead. spam was told nothing, and need never know |
| `1 on the card, in 176 bytes of it`, first and last | The card let go of eggs's program and its memory. spam's is where it was |
| `interrupt [2]`, for eggs and then for ham | ham has the channel eggs had: a new user gets the lowest one that is free |

💡 `eggs.close()` returns only once the card has let go. Until then the card might still write an answer into memory that was eggs's, and that nobody else should have been given yet ([a channel's life](../models/accelerator-frontend.md#channels)).

One thing to try: take the line `yield from eggs.close()` out. The script says `❌ The host did not get to the end of its script`, after 20 s of simulated time and about as long on the wall. Nothing went wrong on the card, which does as it was asked, for ever. It is spam that is out of luck, because the card has no notion of a run that has gone on too long. 🎓 On a real host somebody has to be there to end it, and in step 8 that is Linux.

## 4. A card with no room

```sh
PYTHONPATH=python uv run python examples/card_users.py --scenario "no room"
```

The users have channels of their own and share the rest of the card. Two things can run out:

```text
spam's program lets other cards in, and eggs loads one that does:
  AcceleratorError, status NO_ROOM:
    The accelerator card has no room for the program (NO_ROOM): the program
    exports memory for other cards to reach, and a card has one export
    window, for one program at a time, whichever user's it is. Another has
    it. Wait until that program is unloaded, or use another card.
spam unloads its own, and now eggs's is loaded.
eggs loads a program as big as the card's whole memory:
  AcceleratorError, status NO_ROOM:
    The accelerator card has no room for the program (NO_ROOM): it has too
    little memory free. identify() says how much; unload a program that is
    no longer needed.
```

| Look at | What you are looking at |
|---|---|
| `status NO_ROOM`, the first time | A card has one **export window**: one stretch of its memory that other cards may reach, for one program at a time. spam's program has it, and eggs's wants it. This program is tiny, so memory is not the matter |
| `now eggs's is loaded` | The same program, and nothing changed but that spam unloaded its own |
| `status NO_ROOM`, the second time | Now it is memory: the program asks for all that the card has, and the firmware keeps a little for itself |
| What follows `(NO_ROOM):`, each time | The card says `NO_ROOM` for either reason, and which it was in a number beside it, called `DETAIL`: 1 for memory, 2 for as many programs as it can hold, and 3 for the export window. The runtime turns that into the sentence you read. ⚠️ Firmware from before `DETAIL` says 0, and then the message names every reason there can be |

One thing to try: take the line `yield from spam.unload(spams)` out, and see where eggs's second try gets to.

## 5. The card is reset under both

```sh
PYTHONPATH=python uv run python examples/card_users.py --scenario "reset"
```

A reset is the one thing a user cannot be kept from noticing. Each has sent a run and not yet fetched the answer when the whole card is reset, with `card.reset()`:

```text
Reset, before either has fetched its answer.
spam waits for its run:
  ChannelLost:
    The card was reset, and this channel went with it, its programs and its
    runs. Once the card is up again, open another with its open_channel(),
    and load them again.
eggs waits for its run:
  ChannelLost:
    The card was reset, and this channel went with it, its programs and its
    runs. Once the card is up again, open another with its open_channel(),
    and load them again.
Each opens a channel again, and loads its program again.
spam is answered: 1.5
eggs is answered: 10.5
```

| Look at | What you are looking at |
|---|---|
| `ChannelLost`, twice | Every channel went with the reset, whoever asked for it. Each user finds out at its own next move, here as it waits for its run |
| `its programs and its runs` | The card's memory of them is gone, answers that were not fetched yet among them. So the run has to be sent again, and not only waited for |
| `spam is answered: 1.5`, at the end | A new channel, the program loaded again, and the work goes on. That is all a user has to do, and nobody can do it for them: only spam knows what spam had loaded |

🎓 `sp.ChannelLost` is a kind of `sp.CardWasReset`, so software written for one user of a card, which already loads its programs again after a reset, has one thing more to do: open a channel.

One thing to try: have the card closed and not reset, `card.close()` in place of `card.reset()`. The users are told so, and then there is no card to open a channel on.

## 6. A blade, its fabric manager and two users

One card was the rehearsal. A **blade** is a server with a host, four cards and a **switch**, which joins the cards by a fast link of their own, the **scale-up link** ([Scale-up, from the start](../scale-up.md)). The **fabric manager** is the software on the host that sets that link up and keeps it working. So here the cards have three users:

- the fabric manager, on the control channel of every card;
- spam, whose model is split across all four cards, on a data channel of each;
- eggs, whose whole model is on card 2, on the other data channel there.

```sh
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --two-users
```

Both ask their model to go on from the same eight letters:

```text
process 0: host, switch, card, card1, card2, card3
refused This program reaches other cards across the scale-up link, and the fabric is not ready: no fabric manager has given the cards their IDs and the fabric its routes. Bring the fabric up first, with the bring_up() of a socpuppet.FabricManager, or a GridFabricManager for cards with no switch between them.
in use card channel 1, card1 channel 1, card2 channels 1 and 2, card3 channel 1
refused card 2's other user: The accelerator card has no room for the program (NO_ROOM): the program exports memory for other cards to reach, and a card has one export window, for one program at a time, whichever user's it is. Another has it. Wait until that program is unloaded, or use another card.
tokens em?kkkkk
beside card 2's other user: em?kkkkk
sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card1: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card2: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card3: 192 writes, 192 atomics, 0 reads, 787200 bytes
done
```

| Look at | What you are looking at |
|---|---|
| `refused This program reaches other cards …` | Before the fabric manager has set the link up, a program that uses it is refused. It is there with no second user too |
| `in use … card2 channels 1 and 2` | The data channels the host has enabled, read from the cards' own registers. spam has channel 1 of every card, and eggs channel 2 of `card2`. The fabric manager's are not in the list, since every card has its control channel |
| `refused card 2's other user: … NO_ROOM` | Step 4 again. eggs first tries a part of the split model on card 2, spam's part has the export window, and the card says no. eggs then loads the whole model, which needs no other card and exports nothing |
| `tokens em?kkkkk`, and `beside card 2's other user: em?kkkkk` | spam's answer and eggs's. It is one model, split and whole, so they have to agree. The example checks that they do |
| `sent card2: 192 writes` | What crossed the scale-up link. Card 2 sent as much as the others: eggs sent nothing |

Now take `--two-users` away. What each card sent is the same to the byte. 💡 eggs costs spam time, because card 2 does its runs one after the other, and nothing else ([two users of one card](../blade.md#two-users-of-one-card)).

### An engine for each of them

A card can have more than one tensor engine, and then its users need not take turns. Give every card two:

```sh
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --two-users --engines 2
```

Each user now **activates** its programs: the card sets an engine aside for them, and nobody else's run is put on it.

```text
process 0: host, switch, card, card1, card2, card3
refused This program reaches other cards across the scale-up link, and the fabric is not ready: no fabric manager has given the cards their IDs and the fabric its routes. Bring the fabric up first, with the bring_up() of a socpuppet.FabricManager, or a GridFabricManager for cards with no switch between them.
in use card channel 1, card1 channel 1, card2 channels 1 and 2, card3 channel 1
engines idle: card: 1 of 2, card1: 1 of 2, card2: 0 of 2, card3: 1 of 2
meanwhile the fabric manager finds card2 is number 2, and that card has sent 0 bytes
beside card 2's other user: em?kkkkk
tokens em?kkkkk
engines idle again: card: 2 of 2, card1: 2 of 2, card2: 2 of 2, card3: 2 of 2
sent card: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card1: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card2: 192 writes, 192 atomics, 0 reads, 787200 bytes
sent card3: 192 writes, 192 atomics, 0 reads, 787200 bytes
done
```

| Look at | What you are looking at |
|---|---|
| `engines idle: … card2: 0 of 2` | spam has an engine of every card, and eggs one of `card2`. A third user who asked `card2` for an engine now would be refused |
| `meanwhile …`, then `beside …`, then `tokens …` | The host starts spam's run on every card but the first, so it waits, with an engine of card 2 in its hands. eggs has its whole answer in that time. With one engine eggs would have waited too |
| `engines idle again: … 2 of 2` | Both users have gone, and their engines came back with them |

Now reset card 2 under both, in the middle of a run of spam's:

```sh
PYTHONPATH=python uv run python examples/blade_show.py --cores 1 --two-users --engines 2 --scenario "card reset mid-job"
```

```text
process 0: host, switch, card, card1, card2, card3
fault: card 2 is reset through its register, mid-job
saw card 0's run ended ABORTED at step 14
saw card 1's run ended ABORTED at step 16
saw card 2's run was lost to a reset of its card
saw card 3's run ended LINK_DOWN at step 12
saw card 2's other user lose its channel, and its program and its engine with it
saw card 2's link go down, on port 2
did mark the fabric not ready
did take card 2 out of the fabric
did reset port 2, and its link trained again
did give card 2 its ID 0x3c
did route ID 0x3c to port 2
did mark the fabric ready
did load every card's program again
did start card 2's other user again
tokens em?kkkkk
beside card 2's other user: em?kkkkk
done
```

| Look at | What you are looking at |
|---|---|
| `saw card 2's other user lose its channel, …` | A reset is the whole card's, so eggs loses what it had there, though nothing was wrong with its own work |
| `did load every card's program again`, and `did start card 2's other user again` | spam loads on all four cards, because its run was across all four. eggs loads on the one it lost |
| `tokens em?kkkkk`, and `beside card 2's other user: em?kkkkk` | The same eight letters from both, after the mend |

Try `--scenario "link down"` as well: eggs's model needs no link, so it answers while the link is down ([what each fault costs whom](../blade.md#when-things-go-wrong)).

## 7. The tests behind all this

```sh
uv run pytest tests/python/test_accelerator_users.py -q
uv run pytest tests/python/test_accelerator_channels_contract.py -q
uv run pytest tests/python/test_blade.py -k "Two" -q
```

- The first is the runtime's side: every step of this lab, and users who come, load and go while another's run never ends.
- The second is what any firmware owes its users, asked of 🎭 the stand-in and of the real Zephyr firmware. The real half is skipped, and says so, where that firmware is neither built nor to be fetched.
- The third is step 6, on one core and on more, with both firmwares.

## 8. Two programs under Linux 🐧

So far the users were a few functions in one script. On a real machine they are programs, and the card's driver, in the Linux kernel, stands between them and the card. A program opens the card's device, the file `/dev/accel/accel0`, and that is all it does to have a channel. Files are closed by the kernel when a program ends, however it ends.

⚠️ From here on you need the **guest**: a whole second computer with a Linux of its own, played by QEMU, an open emulator, with the simulated card in one of its slots. It needs an x86-64 Linux machine, and what [setup, step 8](../setup.md#8-vfio-user-optional) builds. The card's firmware is still the stand-in, so nothing else.

```sh
PYTHONPATH=python uv run python examples/card_users_linux.py
```

It takes about a second or two on a 24-core Intel desktop. After a few lines of the guest's own as it starts, there is a session as you would type it, `#` at the shell and `>>>` in Python. The Python prompt is spam, and `struct.unpack` turns the card's four bytes back into a number. `program` adds 1 to a number, `half` is 0.5, and a `host` carries out what is asked of the card:

```text
>>> host = UserSpaceHost()
>>> spam = open_card("/dev/accel/accel0")
>>> handle = host.carry_out(spam.load(program.image()))
>>> struct.unpack("<f", host.carry_out(spam.run(handle, half, 4)))
(1.5,)
# awk '/0000:00:01.0/ {print $NF, $2}' /proc/interrupts
0000:00:01.0 0
0000:00:01.0-channel1 2
0000:00:01.0-channel2 0
# python3 /program/hold_a_card.py & echo $! > /eggs.pid
eggs: I have a run on the card, and it never ends.
# awk '/0000:00:01.0/ {print $NF, $2}' /proc/interrupts
0000:00:01.0 0
0000:00:01.0-channel1 2
0000:00:01.0-channel2 1
>>> ham = open_card("/dev/accel/accel0")
NoChannel: Every channel of the card at /dev/accel/accel0 is in use: whoever opens its device has one until they close it, and a card made with no data channels can be open only once. Close one first, or make the card with more data channels (channels=, where its board is made). One that was closed just now is free once the card has let go of it.
>>> job = host.carry_out(spam.execute(handle, half, 4))
# kill -9 $(cat /eggs.pid)
>>> struct.unpack("<f", host.carry_out(spam.wait(job)))
(1.5,)
>>> host.carry_out(spam.identify()).programs
1
>>> ham = open_card("/dev/accel/accel0")
# awk '/0000:00:01.0/ {print $NF, $2}' /proc/interrupts
0000:00:01.0 0
0000:00:01.0-channel1 4
0000:00:01.0-channel2 1
```

| Look at | What you are looking at |
|---|---|
| `spam = open_card("/dev/accel/accel0")` | No word about channels: whoever opens the file has one |
| `-channel1 2` | The kernel's own count of the interrupts, a line for each number the card can send. spam has had two answers, to its load and to its run |
| `hold_a_card.py &` | eggs, a program of its own, started in the background. It opens the same file, and starts a run that never ends |
| `-channel2 1` | eggs's load was answered, on eggs's interrupt. spam's count did not move |
| `NoChannel`, for ham | A third program, when each of the two channels is somebody's. It is step 3's error, `sp.NoChannel`. The kernel's own word for it is `EBUSY`, Linux's "in use", and the runtime says what to do about it |
| `kill -9` | The rudest end a program can have: it is not asked, and gets to close nothing. The kernel closes its files, the driver gives the channel back, and the card stops the run |
| `(1.5,)`, after it | spam's run had been waiting behind eggs's |
| `1`, after `programs` | How many programs the card holds: spam's, and nothing of eggs's |
| `ham`, the second time | It opens. There is a channel again |

🧵 What runs in the guest is `tools/guest/look_at_the_users.py`, and `tools/guest/hold_a_card.py` is eggs. [The driver's page](../models/card-linux-driver.md#several-users-of-one-card) has what else it promises, and `tests/python/test_qemu_guest_shares_a_card.py` holds it to that, a card reset under two programs among it.

## 9. Beside vLLM 🐧

The last act has the whole cast. vLLM, the serving software many real AI servers run, answers a prompt from the four cards, with a worker program for each. Each card has three data channels: the worker has one, socpuppet's **operator** has one, and on card 1 a third program multiplies matrices over and over. The operator is the program that runs the fabric manager. In the middle of a request card 2 is reset.

⚠️ This needs step 8's guest and a second, bigger one with vLLM in it, which is given 8 GiB of memory, and patience the first time ([vLLM on Linux, driving the blade](../vllm-in-the-guest.md) has what to install):

```sh
uv run tools/build_vllm_guest.py     # the vLLM guest's root disk, into build/vllm-guest
uv run pytest tests/python/test_vllm_in_the_guest.py -k "BesideVllmsWorkers" -rA
```

The guest runs `tools/vllm_guest/serve_a_prompt.py --reset-card 2 --mid-request --beside 1`, twice: with the stand-in and with the real firmware. The two take about a minute on a 24-core Intel desktop. [Cards with data channels](../vllm-in-the-guest.md#cards-with-data-channels) has what is said on the way, a line at a time.

| Look at | What you are looking at |
|---|---|
| `"tokens": [29889, 739, …]`, twice | vLLM's two answers, before the reset and across it. They are the same, and the test holds them to what vLLM answers with no card at all |
| `did give card 2 its ID 0x12` | The operator says it. A reset card has forgotten its address on the scale-up link, and the operator, which never let go of the card, gives it back. The worker loads its program again, as in step 5 |
| `beside vLLM, on card 1, 137 of 137 multiplies were right` | The third program, on card 1, noticed nothing. How many it gets done differs from run to run; that all of them are right does not |

## Where next

- [Several users of one card](../models/accelerator-card.md#several-users-of-one-card) has what a user can rely on, with a program of your own to start from.
- [The frontend's channels](../models/accelerator-frontend.md#channels) are the mechanism: the registers, how a channel is opened and closed, and what a driver and a firmware each owe the other.
- [When the operator keeps its cards](../vllm-plugin.md#when-the-operator-keeps-its-cards) is who does what beside vLLM.
- 🧪 [A card of several engines](card-engines.md) is two users whose runs need not take turns.
- 🧪 [A card says what went wrong inside it](card-errors.md) is the same two users when the card itself fails.
- 🧪 [A card boots from its host](card-boot.md) is what happens before any of this can.
