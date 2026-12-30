# F-R-O-G Telegram scraping tool
#### Flexible Research-Oriented Gatherer for Telegram data samples

F-R-O-G collects messages, comments and engagement from public Telegram
channels and groups for research, without any coding. It stores everything in
a documented research database, measures deletions and edits over time, and
includes analysis pages for networks, diffusion and text, plus tools for data
management and pseudonymised sharing.

**The full user manual is in [docs/MANUAL.md](docs/MANUAL.md).**

## Table of contents
1. [Publications](#publications)
2. [Features](#features)
3. [Getting started](#getting-started)
4. [Documentation](#documentation)
5. [Background](#background)
6. [Running from source and building](#running-from-source-and-building)
7. [Cite as](#cite-as)
8. [Credits](#credits)

## Publications

### About F-R-O-G
- Primig, F., & Fröschl, F. (2024). Introducing the FROG tool for gathering Telegram data. *Mobile Media & Communication, 12*(2), 449–453. https://doi.org/10.1177/20501579241244973
- Primig, F., & Fröschl, F. (2024, March 13–15). *Introducing the FROG tool for gathering Telegram data* [Software demonstration]. 69th Annual Conference of the German Communication Association (DGPuK), Erfurt, Germany.

### Studies that used F-R-O-G
- Primig, F. (2024). Thinking different as an act of resistance: Reconceptualizing the German protests in the COVID-19 pandemic as an emergent counter-knowledge order. *Discourse & Society, 35*(4), 481–498. https://doi.org/10.1177/09579265241231593 (early version of F-R-O-G)
- Gong, B. (2025). Opportunities for extremism: A comparative study of German far-right social movement networks on Twitter/X, Telegram, and Gettr. *Information, Communication & Society*. https://doi.org/10.1080/1369118X.2025.2558151 (Telegram accounts of far-right social movements, 2022–2023)
- Stede, M., & Memminger, R. (2025). AfD-CCC: Analyzing the climate change discourse of a German right-wing political party. In *Proceedings of the Fourth Workshop on NLP for Positive Impact (NLP4PI)* (pp. 163–174). Association for Computational Linguistics. https://doi.org/10.18653/v1/2025.nlp4pi-1.14 (Telegram posts of AfD channels, 2019–2025)

### Publications citing F-R-O-G
- Pustet, M., Steffen, E., Mihaljević, H., Stanjek, G., & Illies, Y. (2025). *Civil society in the loop: Feedback-driven adaptation of (L)LM-assisted classification in an open-source Telegram monitoring tool* [Preprint]. arXiv. https://arxiv.org/abs/2507.06734
- Peters, Y., Shah, K., Wang, Y., Gruber, J. B., & Weller, K. (2026). Datcha—Introducing a tool to track data changes and measure (in)consistency in mobile platform data. *Mobile Media & Communication, 14*(3), 597–603. https://doi.org/10.1177/20501579261452767
- Steffen, E., & Mihaljević, H. (2026). Ctrl-F-Resist. Practices, challenges, and technical needs of civil society organizations monitoring the far-right online. *Proceedings of the ACM on Human-Computer Interaction, 10*(6), Article CSCW068. https://doi.org/10.1145/3816916

Have you used F-R-O-G in a publication, thesis or report? Send an e-mail to florian.primig@ifkw.lmu.de or open an issue, and we will add it here.

## Features

#### Collection
- Collect public channels and groups, complete or for a time window, with several Telegram accounts in parallel
- Incremental runs: only new messages are fetched, interrupted runs leave no gaps
- **Monitoring** while F-R-O-G is open, and **background monitoring** while it is closed (Windows Task Scheduler, with end date and wake from sleep)
- **Comments** from linked discussion groups, with commenters' profiles and re-checks for edits and deletions
- Channel time series on every run: subscribers, online count, linked discussion group, reactions, slow mode, description
- Media metadata always; optional media download with size limit
- Live progress banner and an abort button for the whole job; automatic reconnect after short network drops
- Login step by step with clear messages, two-step verification (cloud password) and code resend; API hashes kept in the system credential store

#### Measurement validity
- SQLite research database; all times in UTC
- Engagement (views, forwards, replies, reactions) as time-stamped snapshots with scheduled re-checks (default 1, 6, 24, 168 and 720 hours after publication)
- Edits with full version history; deletions, self-destruct expiries and platform moderation recorded as separate events
- Completeness per channel: message ID gaps, collection lag, deletions by content type
- Reconstruction of deleted messages from forwarded copies (opt-in, separate file)
- References per message: forward origins, links, mentions, hashtags, replies
- Profiles of users, groups and channels (bot, premium, verified, scam/fake, language, …), versioned over time and without extra requests
- Provenance log for every run and generated methods paragraphs

#### Exploring and analysing
- **Data View:** paginated message browser with full-text search, filters, sorting by engagement and a details view (engagement curve, versions, events, comment thread)
- **Networks:** forwards, links and mentions between channels and groups; PageRank, betweenness, components; interactive graph; export for Gephi (GEXF), igraph/networkx (GraphML) and CSV
- **Snowball sampling:** candidates from your collected chats with an explicit, stored rule; waves with all decisions; one click to collect the accepted channels; methods text
- **Diffusion:** forward cascades per original post (size, reach, timing, first spreader) and early-spreader ranking
- **Explore:** activity over time, posting hours and weekdays, top link domains, hashtags, forward sources and mentions
- **Text recipes:** every export ships ready-to-run R (quanteda) and Python scripts for word frequencies, keywords, LDA topics, dictionaries and term trends (no LLMs)

#### Export, sharing and data management
- Research dataset export: all tables as CSV (optionally Parquet) with manifest, README and loaders for R and Python
- Optional pseudonymisation of user identifiers at export (project key or one-time key), with a full explanation of what is and is not replaced
- Exports in the version 1.0 format (CSV/JSON per channel, metadata, Name-ID mappings)
- Data management page: report for data management plans and GDPR documentation; logged retention and erasure actions (deleted content, raw data, user profiles, media, data subject requests)
- Command line interface for servers and scripts (`python -m frog --help`)

#### Ideas for future
1. "Lightweight" scraping to limit necessary storage => Not all message fields are saved
2. Scheduled background monitoring on macOS and Linux from within the program

## Getting started

1. **Telegram account and API ID.** Register a Telegram account in the Telegram app and obtain an API ID and API hash as described [here](https://core.telegram.org/api/obtaining_api_id).
2. **Download and start.** F-R-O-G is a single executable that needs no installation. Put it in a new, empty folder and start it. It creates the folders `AppData` (database, login sessions) and `output` (exports) next to it. Updating from version 1.0: put the new executable in the old folder; existing data is imported automatically on the first start.
3. **Log in.** In *Credentials*, add your phone number, a username of your choice, API ID and API hash, then click *Authorize*. Enter the code Telegram sends to your Telegram app and, if your account uses two-step verification, your cloud password.
4. **Collect.** In *Scraper*, check the *Measurement settings*, add channels and start a scraper job.

The [manual](docs/MANUAL.md) explains every page and setting.

## Documentation

- [docs/MANUAL.md](docs/MANUAL.md): user manual (all pages, exports, command line, measurement notes, troubleshooting)
- Technical background in German: [Baustein 1](docs/baustein-1.md) (data model, operationalisations, pseudonymisation, ephemerality), [Baustein 2](docs/baustein-2.md) (comments, channel time series, Data View, data management, login, background monitoring), [Baustein 3](docs/baustein-3.md) (networks, snowball sampling, diffusion, exploration and text recipes)

## Background
### Motivation and idea
F-R-O-G stands for Flexible Research-Oriented Gatherer for Telegram data. We have built this program to enable researchers, especially those with limited capacity or training in building and maintaining data scraping scripts (e.g. students), to be able to gather Telegram channel data easy and safe. Telegram data has proven more important in recent years for social sciences as (fringe) groups migrated to the messenger service due to deplattforming on other platforms and as dominant platforms such as Facebook or Twitter have risen their hurdles to data access for most researchers. An easy, UI-based way to gather data from Telegram has thus become a matter of accessibility for the research community which we aim to aid here. The program is completely user-interface based, that is it requires no coding to gather data at all.

Version 1.1 extends F-R-O-G from a scraper to a measurement tool for computational social science: messages, engagement, deletions and comments are measured over time and documented, so that the data can be analysed, described in a methods section, shared and managed in line with research data management and data protection requirements.

### Technologies used
The core of F-R-O-G is written in Python and builds on the [Telethon](https://docs.telethon.dev/en/stable/) package, which offers an interface to the Telegram API. The graphical interface uses [pywebview](https://pywebview.flowrl.com/) with HTML, CSS and JavaScript, served by a local [Flask](https://flask.palletsprojects.com/) web server. Research data is stored in [SQLite](https://www.sqlite.org/) (with full-text search); [TinyDB](https://tinydb.readthedocs.io/en/latest/index.html) with [tinydb-encrypted-jsonstorage](https://pypi.org/project/tinydb-encrypted-jsonstorage/) keeps credentials and the error log, and [keyring](https://pypi.org/project/keyring/) the API hashes in the system credential store. [pyarrow](https://arrow.apache.org/docs/python/) writes Parquet exports, [tzdata](https://pypi.org/project/tzdata/) provides time zones, [tendo](https://pypi.org/project/tendo/) adds necessary functionality to Python, and [PyInstaller](https://pyinstaller.org/en/stable/) builds the executable.

## Running from source and building

Requires Python 3.10 or newer.

```
pip install -r requirements.txt
python dev.py           # start the program from the source code
python build.py         # build the executable into dist/F-R-O-G.exe
```

Tests: `pip install -r requirements-test.txt`, then `pytest` and `mypy`.

## Cite as
Please cite the software version you used and, where possible, the software paper:

- Fröschl, F., & Primig, F. (2026). *F-R-O-G Telegram scraping tool* (Version 1.1.0) [Computer software]. https://github.com/Froschi1860/F-R-O-G-Telegram-scraping-tool
- Fröschl, F., & Primig, F. (2023). *F-R-O-G Telegram scraping tool* (Version 1.0.0) [Computer software]. https://github.com/Froschi1860/F-R-O-G-Telegram-scraping-tool
- Primig, F., & Fröschl, F. (2024). Introducing the FROG tool for gathering Telegram data. *Mobile Media & Communication, 12*(2), 449–453. https://doi.org/10.1177/20501579241244973

GitHub's "Cite this repository" button (from `CITATION.cff`) gives the current version in APA and BibTeX. Changes between versions are listed in [CHANGELOG.md](CHANGELOG.md).

## Credits
### Code Development
Copyright (c) 2023-Present Fabian Fröschl  
Fabian Fröschl [GitHub](https://github.com/Froschi1860)

### Version 1.1 (research database, ephemerality, comments, analysis modules)
Florian Primig

### Project overview & research implementation
Florian Primig [FH Berlin](https://www.polsoz.fu-berlin.de/en/kommwiss/arbeitsstellen/digitalisierung_partizipation/team/fprimig/index.html)

### Licence notes of packages used
#### Telethon
Copyright (c) 2016-Present LonamiWebs  

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:  

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.  

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

#### Pywebview
Copyright (c) 2014-2017, Roman Sirokov  
All rights reserved.  

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its
  contributors may be used to endorse or promote products derived from
  this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

#### Flask
Copyright 2010 Pallets  

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

* Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS “AS IS” AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

#### TinyDB
Copyright (C) 2013 Markus Siemens <markus@m-siemens.de>  

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:  

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.  

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

#### TinyDB Encrypted JSON Storage
Copyright (c) 2020 Stefan Thaler  

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:  

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.  

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

#### Further packages
- [keyring](https://pypi.org/project/keyring/): MIT License
- [pyarrow](https://pypi.org/project/pyarrow/): Apache License 2.0
- [tzdata](https://pypi.org/project/tzdata/): Apache License 2.0
- [tendo](https://pypi.org/project/tendo/): Python Software Foundation License
- [PyInstaller](https://pyinstaller.org/): GPL 2.0 with an exception that allows distributing built programs under any license

- Frog icon
Icon made by Freepik from www.flaticon.com

