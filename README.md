# FOC in Kodi

## Description

A Kodi add-on that synchronises Restim style funscript bundles with a FOC Stim device over your local WiFi network.

* No additional control software needed. Kodi handles all the processing and sends output to the FOC Stim directly.
* Simplifies electrode connections by using the same physical setup for all content.
* Allows specifying parameters on a per-video basis so you can have the exact experience the creator intended.
* Supports both 3 and 4 phase configurations.
* Very reliable and consistent sync (since the code is running within the video player itself).

## Installation

Download the .zip file for the latest build from the [releases page](https://github.com/Amethyst-Sysadmin/FOCinKodi/releases/).

Use the "Install from zip file" option in Kodi (found under Settings/Add-ons) to install it.

On Android and Android TV boxes, if Kodi cannot see the .zip file, you might need to grant the Kodi app permission to access all files (as it can only see media files by default).

The add-on provides a settings page where it is necessary to configure the IP address of your FOC Stim device. Most users will also want to adjust other settings there later, such as electrode calibrations and sync offset.

## Files and naming

The add-on looks for supported haptic files alongside the videos you're playing. They must have EXACTLY the same base filename as the video, and the extensions shown below.

Required files:
* For 3-phase: `<video>.alpha.funscript` + `<video>.beta.funscript`
* For 4-phase: `<videothe>.e1.funscript` + `<video>.e2.funscript` + `<video>.e3.funscript` + `<video>.e4.funscript`

The following optional files are also supported, and will control additional aspects of the output:
* Volume: `<video>.volume.funscript`
* Carrier frequency: `<video>.frequency.funscript`
* Pulse frequency: `<video>.pulse_frequency.funscript`
* Pulse width: `<video>.pulse_width.funscript`
* Pulse rise time: `<video>.pulse_rise_time.funscript`

You can also provide a `<video>.foc.ini` file alongside the video in order to specify the parameter ranges and the electrode layouts that should be used when playing it (explained further below).

## Electrode setup

FOC in Kodi expects you to always connect your electrodes in "low to high" physical order (the same convention Howl uses). For example in a three phase setup you would connect your lowest electrode to the first (leftmost) socket on the FOC, your middle electrode to the second socket, and your highest electrode to the third socket. The physical setup is the same every time, regardless of what content you are playing.

Instead of changing physical connections, FOC in Kodi lets you set what electrode ordering the content you are playing expects. It then automatically remaps this in software to our fixed physical layout. So you still feel the right sensations in the right places, without ever having to move electrodes around for different files.

You should set the layout that the content you're playing expects either in the add-on settings (under "Electrode layouts") or in your video specific .foc.ini file.

The expected layout is specified in a comma separated list of numbers. The list position reflects the socket order (so the first number is "what would be plugged into the first socket"). The number is the height of the electrode, with 1 being the lowest.

For example if a four-phase file originally used the opposite convention to this add-on and wanted its electrodes in descending order (with the highest plugged into the first socket), you would specify 4,3,2,1.

The majority of three-phase files currently use expected order 2,3,1 (middle electrode plugged into the first socket), so this is already set as the default layout for triphase.

## Electrode calibration

You can set calibration values for your electrodes in the add-on settings menu. Correctly balancing sensations between them can significantly improve your experience.

Some funscript bundles are provided that make accurate calibration much easier. To use them, add any video you like alongside the scripts, and give it the same name (e.g. "FOC_Calibration_3_Phase.mp4"). Then when you play that video in Kodi, the calibration pattern will play.

The calibration patterns place maximum intensity at each electrode in turn, at 0.5 second intervals. You should adjust the calibration sliders in the add-on's settings until all of your electrodes are approximately equal, with you feeling the same intensity all the time.

The best way to do this is to leave the slider for the weakest electrode at 0.0, and reduce the sliders for the electrodes that feel stronger, until all the sensations match.

Note that due to a Kodi limitation, changes to the calibration sliders will not take effect until you press "OK" to close the add-on settings window. So you will probably have to adjust a little, OK the window, then feel the difference. Repeating several times until you get the desired result and the pattern feels equal intensity at all your electrodes.

There are no gaps in the calibration pattern. If parts of it feel missing, your electrodes are probably very imbalanced, with some feeling much stronger than others.

## Per-file settings

You can optionally provide a `<video>.foc.ini` file alongside your video to specify the parameter ranges and electrode layouts that should be used when playing it.

For example for Euphoria 8 from Milovana, you would place the following content in a `Euphoria 8.foc.ini` file (based on the creator's recommended settings).

```ini
[focstim]
carrier_frequency_min_hz      = 600
carrier_frequency_max_hz      = 1200
pulse_frequency_min_hz        = 10
pulse_frequency_max_hz        = 200
pulse_width_min_cycles        = 2
pulse_width_max_cycles        = 20
pulse_rise_time_min_cycles    = 1
pulse_rise_time_max_cycles    = 10
electrode_order_3ph           = 2, 3, 1
electrode_order_4ph           = 1, 2, 3, 4
```

The example above includes all the available fields. Parameters that you specified in the .foc.ini file will override the add-on's normal presets.

You can use only a subset of the fields and not list all of them. However you must include both the min and max keys when specifying any of the ranges (even if you want a fixed value and they will both be the same).

## Presets

The add-on includes the following settings presets. The active preset will be used if the video you're playing does not have a .foc.ini file (or for any parameters your file does not define).

  | Preset | Carrier | Pulse freq | Pulse width | Pulse rise |
  |---|---|---|---|---|
  | Default | 800–1500 Hz | 0–100 Hz | 3–10 | 2–20 |
  | Punchy | 800–1500 Hz | 0–100 Hz | 3–20 | 2–20 |
  | Spicy | 800–1500 Hz | 0–200 Hz | 3–10 | 2–20 |
  | Punchy + Spicy | 800–1500 Hz | 0–200 Hz | 3–20 | 2–20 |
  | RIP | 800–1500 Hz | 0–200 Hz | 3–20 | 2 fixed |

## Known issues and limitations

* Your FOC Stim device already needs to be correctly configured for your WiFi network. You'll need to do that in Restim, since this add-on does not implement WiFi setup.
* The add-on's settings do not change live as you adjust them, and are only applied when you press "OK" in the settings window. This is particularly annoying for certain sliders such as calibration and sync. This is a limitation of Kodi's add-on framework.
* It's a nuisance to get to the add-on's settings when playing a video (requires navigating several menus). Unfortunately it's not possible to add a button for this to the OSD (since Kodi does not provide a hook for add-ons to do this).
* Playback speeds other than 1x are not supported.
* All my testing was done with Kodi 21.3 (Omega). Other Kodi versions may or may not work.

## Troubleshooting

The add-on logs various information to Kodi's main log file "kodi.log". See [this page](https://kodi.wiki/view/Template:LogfilePath) for where to find the log file on various platforms. Search the log for "[FOCinKodi]" to find the relevant lines. The log is in chronological order, so information about what you just did will generally be at the bottom. If something isn't working, analysis of the log will often help to determine why.

## AI disclosure

This was a quick project I wanted for personal use, and later decided to release. AI was heavily used for the implementation, with an LLM writing 100% of the original code (everything that wasn't pinched from Restim).

* Specification and design: Human
* Implementation and code: AI
* This readme: Human

## Contribution policy

Only pull requests that provide bug fixes will be considered. I am too lazy to review PRs for this project, so if you want to add features, please make your own fork.

## Licence

All original code is released under the MIT License. This is a very permissive license that allows you to make modifications, or use it in your own projects, including commerical use.

Many core functions (such as signal maths and protocol handling) are taken directly from or minimally adapted from [Restim](https://github.com/diglet48/restim) (MIT, © diglet48).
