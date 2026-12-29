---
title: Radiation
sub: Geiger counters, background and honest doses
kit: MTools Geiger module on the EXT header
apps: geiger
see: the-zero, image-sensors
facts:
  Tube: M4011 or J305 glass GM tube (MTools)
  Sees: beta and gamma; the glass stops alpha
  Background: about 25 CPM on an M4011
  App factor: 0.0065 µSv/h per CPM (M4011)
  US average: 6.2 mSv a year, half natural (NRC)
---
Ionising radiation is radiation with enough energy per particle to knock electrons off atoms. At everyday levels it arrives a few events at a time: a decaying nucleus in the soil, a cosmic-ray muon from the upper atmosphere. A Geiger counter turns each of those events into a click.

## Alpha, beta, gamma

Wilhelm Röntgen found X-rays in 1895, and Henri Becquerel found that uranium salts emitted something similar on their own a few months later. Ernest Rutherford named the first two kinds of that emission alpha and beta in 1899, by how easily they were stopped.

- Alpha particles are helium nuclei. A sheet of paper or the dead outer layer of skin stops them; they are a hazard only when the source is breathed in or swallowed.
- Beta particles are electrons, stopped by a few millimetres of plastic or aluminium.
- Gamma rays and X-rays are photons, the same thing from different sources: gamma from the nucleus, X-rays from the electrons around it. They pass through the body and are only reduced, never fully stopped, by lead or concrete.

## The Geiger–Müller tube

Hans Geiger and his student Walther Müller built the practical counting tube at Kiel in 1928. It is a sealed tube of low-pressure gas with a thin wire down its centre held at about 400 V against the wall. When radiation frees a single electron in the gas, the field near the wire accelerates it hard enough to free others, and the avalanche spreads along the whole wire. Every event, large or small, produces the same full-sized pulse. A trace of halogen gas in the fill quenches the discharge so the tube is ready again.

That design makes the tube sensitive and simple to read, and it throws information away. A Geiger counter cannot tell an alpha from a gamma or a weak photon from a strong one. After each pulse the tube is blind for a small fraction of a millisecond, so at very high rates it undercounts. The M4011 and J305 tubes used on hobby boards have glass walls, which alpha particles cannot cross; they count beta and gamma.

## Counts and dose

The tube gives counts per minute (CPM). Dose is something else. The gray is one joule of energy absorbed per kilogram; the sievert, named after Rolf Sievert, weights that energy by the kind of radiation and the organs it reaches, and is the unit used for health. Turning CPM into microsieverts per hour needs a factor that depends on the tube's size, its wall and the energy of the radiation. The M4011's quoted figure is about 154 CPM per µSv/h. Such factors are usually measured with a single gamma source, commonly caesium-137, and hold only for gamma rays of similar energy.

Radioactive decay is random, so counts follow Poisson statistics: the uncertainty of a count of N is about √N. A one-minute count of 25 is really 25 ± 5, a 20 % spread. Ten minutes gives 250 ± 16, close to 6 %. Small differences only show up in long counts.

## Background

Everything on Earth sits in natural radiation. In the United States the average person receives about 6.2 mSv a year, according to the Nuclear Regulatory Commission: half from natural sources and most of the rest from medical imaging. The largest natural share comes from radon, a gas from the decay of uranium in soil that collects in basements; its alpha dose lands in the lungs and is invisible to a glass tube. The rest comes from cosmic rays, which grow stronger with altitude, from rocks and soil, and from inside the body: an adult carries about 4,000 becquerels of potassium-40, meaning 4,000 atoms decaying every second. A one-way flight across the United States adds about 0.035 mSv by the CDC's figure, around four days of natural background.

At ground level a counter typically reads around 0.1 µSv/h, more on granite or in the mountains. A few household objects read clearly higher:

- red-orange Fiesta dinnerware glazed with uranium oxide, made 1936–1943 and again with depleted uranium from 1959
- older gas-lantern mantles containing thorium; Coleman switched to yttrium around 1990, though thorium mantles are still sold elsewhere
- potassium chloride salt substitute, a few thousand becquerels per tub

A banana holds about 15 Bq of potassium-40, roughly one three-hundredth of what the person holding it carries. No hobby counter can tell it from the background.

## Try it

Fit the Geiger module to the EXT header and open `geiger`. The title shows `GM ok` when the pulse line is live; `no cap` means the module was not found and the numbers are simulated background.

1. Press `t` until the chip names the tube on the module (M4011 or J305). Press `s` to turn the click on or off.
2. Press `r` and leave the Zero on a table for ten minutes. Divide the total by ten for the mean CPM and compare it with √N above. The minute-to-minute wobble on the sparkline is Poisson noise.
3. The status word below the numbers is the app's own ascending scale: `low` under 0.10 µSv/h, `normal` under 0.30, then three higher steps up to `very high`. Ordinary background lands in the first two.
4. Reset, then lay a tub of salt substitute against the tube for ten minutes. A small rise over the background count, if one shows, is potassium-40. A banana in the same place should change nothing measurable.
5. If a piece of old red Fiesta ware or a thorium mantle is at hand, hold it near the tube. The click becomes a crackle. Keep such items whole, do not grind or burn them, and wash hands after handling.
