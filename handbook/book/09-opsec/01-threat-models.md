---
title: Threat models
sub: Who is watching, what they can do, and what to do about it
kit: a GPS receiver (for positions on the map)
apps: wardrive
see: trackers, cellular, wardriving, counter-surveillance
facts:
  Origin: Purple Dragon survey, Vietnam, 1966–67
  US policy: NSDD 298, 22 January 1988
  Steps: information, threat, weakness, risk, fix
  Indicator: an observable clue to a secret
---
Operations security is the practice of keeping an adversary from assembling something sensitive out of details that are not secret on their own. A flight plan, a change in radio traffic and a light left on late in an office are each harmless. Read together by someone who is looking, they can announce a raid. The method starts from what an adversary wants to know and works back to the routes by which they could learn it.

## The Purple Dragon survey

By the summer of 1966 it had become clear to American commanders that North Vietnam often had warning of their bombing raids. Admiral U. S. Grant Sharp, commander in the Pacific, set up a survey team under the code name Purple Dragon, drawn from the services, the Defense Intelligence Agency and the National Security Agency. Its working rule, in the words of the NSA's later history, was to "put ourselves in the position of the adversary and study our operations step by step".

On the B-52 raids the team found a likely source in civil aviation procedure. A flight crossing from one air traffic zone to the next needed an altitude reservation, and the receiving centre announced the route, height and times to its neighbours in a Notice to Airmen. In December 1966 two North Vietnamese radio stations broadcast warnings of 34 percent of the B-52 missions, on average eight and a half hours ahead. After the team's changes, by April 1967, the figure was five percent, with under thirty minutes' warning.

## The five steps

The method spread to every US command before the war ended, and National Security Decision Directive 298, signed on 22 January 1988, extended it to the whole government in five steps.

1. Identify the critical information: the few facts whose loss would do real harm.
2. Analyse the threat: who wants those facts, and what they can do to get them.
3. Analyse the vulnerabilities: the *indicators*, observable actions or emissions that point to the facts.
4. Assess the risk: how likely each leak is to be exploited, and how much it would hurt.
5. Apply countermeasures, starting where the risk is highest and the cost lowest.

The order matters. A countermeasure picked before the threat is known is usually aimed at the wrong adversary, and it can draw attention. Unusual precautions are themselves an indicator: a person who suddenly leaves the phone at home, or sweeps a car every morning, looks different from one who does neither.

## Three adversaries

The same person faces very different adversaries, and each one changes the answer.

A stalker who knows the target personally has physical access and very little else. The usual tools are a Bluetooth tag in a bag or car, a GPS tracker under a bumper, a shared account or a phone with location sharing quietly switched on. Radio sweeps, tracker alerts on the phone and a check of every account's sign-in and sharing settings address almost all of it.

A data broker has no interest in anyone in particular. It buys location and identifiers in bulk from advertising SDKs inside apps. Separately, Wi-Fi positioning services run by Google, Apple and others map access points to places so that phones can locate themselves. A sweep for planted devices finds nothing, because nothing was planted. What helps here is fewer apps, location permission only where it is needed, and an access point name ending in `_nomap`, which Google and Apple honour by leaving that network out of their location databases.

A state works mostly through records that already exist. In Carpenter v. United States, decided in 2018, the US Supreme Court considered 127 days of a suspect's cell-site records obtained from his carrier, 12,898 location points in all, and ruled that police need a warrant for them. Against an adversary like this, gadgets matter much less than which companies hold which data, and a phone that travels with its owner leaves a record at the carrier wherever it goes.

The attacker runs the same analysis in reverse and calls it reconnaissance, listing what is public and what is cheap to observe. A threat model on the defending side is a guess at that list.

## Try it

`wardrive` records what an outsider can map with a radio and a GPS fix. Here it shows how a home network looks to a positioning database.

1. Open `wardrive` with the GPS connected. The setup screen lists the receivers it found. Press `space` to start a new run.
2. Walk around the block for ten minutes. On the dashboard the network count rises; `tab` cycles to the list and the map.
3. Press `space` to stop and save. In the run, press `tab` for the list, find your own network and press `enter`. The detail shows its address and maker, its security, the best signal and the position recorded for it.
4. Count the networks whose names give away a family name, a flat number or a business. Each one is an indicator tied to a place.

Then write the five steps down for one asset, such as a home address: who would want it, which indicators point to it, and which single change costs least. The run stays on the Zero; `w` would upload it to WiGLE, so leave it unpressed.
