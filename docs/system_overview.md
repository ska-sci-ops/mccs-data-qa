# SKA-Low production system overview

This note shows how the production (`low-aa`) deployment of SKA-Low fits together, so that when you read a QA event
(a release, a firmware change, or a telmodel or configuration change) you can see where in the system it acts. It
describes production at ska-low 32.6.0-dev.ce95b739b, the version that `ska-low-deploy` `main` pinned on 18 December
2026.

The note draws on these public sources:

* `ska-low-deploy`: `helmfile.d/helmfile.yaml.gotmpl`, `helmfile.d/values/low-aa/*.yaml`,
  `helmfile.d/config/config-low-aa.yaml`, `helmfile.d/templates/submodule-config.yaml`.
* `ska-telescope/ska-low` at `e95b739b`: `charts/ska-low/Chart.yaml` (component charts) and `charts/ska-low/values.yaml`
  (image tags and defaults).
* `ska-telescope/ska-low-helmfile-templates` at `80f85e64`: the templates that turn telmodel data into MCCS Tango devices.
* `ska-telescope/mccs/ska-low-mccs-spshw` at `19.0.0` (`download_firmware.sh`, `CHANGELOG.md`) and
  `ska-telescope/low-cbf/ska-low-cbf-proc` at `1.0.0` (`charts/ska-low-cbf-proc/values.yaml`).
* `ska-telescope/ska-low-tmdata` at `2026.10.21` (`tmdata/stations/s8-1.yaml`).
* `mccs_data_qa/station_ids.py` for station IDs (345 is S8-1).

Anything marked (inferred) comes from general SKA-Low knowledge rather than from these files.

The acronyms used throughout are QA (quality assurance), MCCS (Monitoring, Control and Calibration Subsystem), TPM
(Tile Processing Module), DAQ (data acquisition), PaSD (Power and Signal Distribution), CSP (Central Signal Processor),
LMC (Local Monitoring and Control), CBF (Correlator and Beamformer), PST (Pulsar Timing), PSS (Pulsar Search), SDP
(Science Data Processor), TMC (Telescope Monitoring and Control), OSO (Observatory Science Operations), SAT
(Synchronisation and Timing) and CPF (central processing facility).

Production runs on two Kubernetes clusters, which the helmfile calls 'releases':

| Release | kubeContext | Tango database | What runs there |
|---|---|---|---|
| `south` | `infra:au-aa-k8s-master01-k8s` | `databaseds.ska-low.svc.low.internal.skao.int` | Charts tagged `south`: OSO, TMC, CSP.LMC, CBF, PST, PSS, SDP |
| `north` | `infra:au-sou-s08-tcpf-a1-mccs01-k8s` | `databaseds.ska-low.svc.mccs.low.internal.skao.int` | Charts tagged `north`: MCCS (mccs, spshw, pasd, daq), SAT.LMC, WMS, UPS/PDU devices |

Both clusters use the namespace `ska-low`. The Tango archiver and bandpass classification charts carry no cluster
tag; the archiver is configured in both clusters' values, whereas the helmfile applies the bandpass classifier
template to `north` only.

## 1. Signal and data path

```mermaid
flowchart LR
  subgraph FIELD["Station in the field: 21 stations deployed, S8-1..6, S9-1..5, S10-1..6, S13-1..4"]
    ANT["Antennas<br/>256 per station<br/>SKALA4.1 EEPs"]
    SB["SMART boxes<br/>24 per station<br/>one port per antenna"]
    FNDH["FNDH and FNCC<br/>feed the SMART boxes<br/>over the PaSD bus"]
    TPM["TPMs, 16 per station<br/>in 2 subracks, PDU powered<br/>channelise and station-beamform"]
    FNDH -->|"power, modbus"| SB
    SB -->|"power"| ANT
    ANT -->|"RF to TPM fibre input<br/>RF over fibre (inferred)"| TPM
  end

  subgraph NORTH["north cluster: MCCS"]
    DAQ["MCCS DAQ receivers per station<br/>main, bandpass, calibration"]
    LOCAL["DAQ node local storage<br/>daq-data-sync"]
    SOLVER["Calibration solver<br/>reads DAQ data and EEPs"]
    STORE["Calibration store<br/>Postgres"]
    CALIB["Station calibrator"]
    CLASS["Bandpass classifier"]
    REPO["daq-data-repository<br/>CephFS 5000 Gi"]
    JHUB["JupyterHub<br/>/home/jovyan/daq-data"]
    SPIDER["mccs-spider and this QA repo<br/>db/latest.parquet to acacia"]
    DLM["DLM client<br/>registers DAQ files"]
  end

  subgraph SOUTH["south cluster and CPF hardware"]
    P4["P4 switch p4_01<br/>station links on ports 2/0, 3/0, 4/0<br/>100 Gb/s"]
    ALVEO["6 Alveo U55C cards<br/>ports 11/0 to 16/0<br/>corr, pst, pss firmware"]
    SDP["SDP<br/>visibilities (inferred)<br/>to sdp-products"]
    PST["PST<br/>GPU node au-aa-pst01"]
    PSS["PSS"]
  end

  TPM -->|"station beams, SPEAD<br/>to the CSP ingest address<br/>long-haul link (inferred)"| P4
  P4 <-->|"beams in, products out (inferred)"| ALVEO
  P4 -->|"port 32/0, sdp_001"| SDP
  P4 -->|"port 29/0, pst_001"| PST
  P4 -->|"port 30/0, pss_001"| PSS

  TPM -->|"LMC data, SPEAD<br/>sdn-sps-daq network"| DAQ
  DAQ -->|"calibration DAQ<br/>correlations"| LOCAL
  LOCAL --> SOLVER
  SOLVER -->|"solutions (inferred)"| CALIB
  CALIB -->|"CalibrationStoreName"| STORE
  CALIB -->|"apply to TPMs<br/>via station and SpsStation (inferred)"| TPM
  DAQ -->|"bandpass DAQ<br/>x and y bandpasses"| CLASS
  LOCAL -->|"daq-data-sync"| REPO
  REPO --> JHUB --> SPIDER
  REPO --> DLM
```

Each antenna draws power from one SMART box port and sends its signal to one TPM fibre input. The telmodel station
file records this wiring (`smartbox`, `smartbox_port`, `tpm`, `tpm_fibre_input`), together with each antenna's delays
and attenuation. The TPMs channelise the signals and form the station beam, which travels to the P4 switch in the CPF.
There, the CBF allocator's `hardware_connections` in `values/low-aa/south.yaml` list 17 station links: S8-1 to S8-6,
S9-1 to S9-5 and S10-1 to S10-6. Stations S13-1 to S13-4 have MCCS devices and DAQs but no `link=stn_` entry, so the
correlator does not see them, and S16 is held at status `surveyed` under LOW-2599. From the switch, the beams pass
through the Alveo cards and on to SDP, PST and PSS.

The QA data come from a second path, inside the `north` cluster. Each station has three DAQ receivers on the
`sdn-sps-daq` network, and the calibration DAQ's files feed the station's solver and calibration store. The same
files are synced to `daq-data-repository`, which JupyterHub mounts at `/home/jovyan/daq-data` and which `mccs-spider`
reads.

## 2. Control and software stack

```mermaid
flowchart TB
  subgraph S["south cluster, Tango DB on low.internal.skao.int"]
    OSO["OSO tools<br/>ska-oso-integration 2.10.2<br/>OET, ODA"]
    TMC["TMC ska-tmc-low 2.19.0<br/>central node, 4 subarray nodes<br/>leaf nodes for CSP, SDP, MCCS"]
    CSP["CSP.LMC<br/>ska-csp-lmc-low 1.12.0<br/>4 CSP subarrays, PSS enabled"]
    CBF["CBF ska-low-cbf 6.0.0<br/>controller, allocator, subarrays"]
    PROC["ska-low-cbf-proc 1.0.0<br/>LowCbfProcessor x4<br/>loads Alveo firmware"]
    CONN["ska-low-cbf-conn 2.3.0<br/>P4 switch connector"]
    PSTD["PST ska-pst 3.0.1"]
    PSSD["PSS ska-pss-lmc 0.6.1"]
    SDPD["SDP ska-sdp 2.10.0"]
    ARCHS["Tango archiver 0.8.4"]
  end

  subgraph N["north cluster, Tango DB on mccs.low.internal.skao.int"]
    CTRL["MCCS controller<br/>low-mccs/control/control<br/>ska-low-mccs 9.1.0"]
    SUB["MCCS subarrays x4<br/>subarray beams, station beams"]
    STN["Station low-mccs/station/sX-Y<br/>x21"]
    SPS["SpsStation, subracks, MccsTile<br/>ska-low-mccs-spshw 19.0.0"]
    FS["FieldStation, FNDH, FNCC,<br/>SMART boxes, PaSD bus<br/>ska-low-mccs-pasd 9.0.4"]
    CAL["Station calibrator, solver,<br/>calibration store<br/>ska-low-mccs 9.1.0"]
    DAQD["MccsDaqReceiver x3 per station<br/>ska-low-mccs-daq 10.2.2"]
    BPC["Bandpass classifier 0.2.1"]
    SAT["SAT.LMC 1.3.0<br/>timing: grandmasters, UTC, end nodes"]
    OTHER["WMS weather station 0.2.2<br/>UPS and PDU devices<br/>Tango archiver"]
  end

  OSO -->|"runs scripts on (inferred)"| TMC
  TMC -->|"CSP subarray leaf node"| CSP
  TMC -->|"SDP subarray leaf node"| SDPD
  TMC -->|"mccs_master, cross-cluster<br/>via tango_host_mccs"| CTRL
  TMC -.->|"MCCS subarray leaf node"| SUB
  CSP --> CBF
  CSP -->|"(inferred)"| PSTD
  CSP -->|"enablePss"| PSSD
  CBF --> PROC
  CBF --> CONN
  CTRL --> SUB
  CTRL --> STN
  SUB --> STN
  STN -->|"SpsStationTrl"| SPS
  STN -->|"FieldStationName"| FS
  STN -->|"StationCalibratorTrl"| CAL
  SPS -->|"ParentTRL"| DAQD
  DAQD -->|"xPolBandpass, yPolBandpass"| BPC
```

Every element of the control stack is a Tango device. The `south` cluster hosts observatory-level control (OSO and
TMC) and the central signal chain (CSP.LMC, CBF, PST, PSS and SDP), whereas the `north` cluster hosts MCCS, which
controls the stations. TMC's subarray nodes reach across to the MCCS controller and subarrays through
`global.tango_host_mccs`, and TMC reads the array layout from the same telmodel source that the helmfile pins. Within
MCCS, each station has one station device, which points to its SpsStation (TPMs and subracks), its FieldStation (PaSD
power) and its station calibrator. The three DAQ receivers belong to the SpsStation, and the bandpass classifier reads
the bandpass DAQ's attributes.

## 3. Deployment and configuration flow

```mermaid
flowchart LR
  subgraph DEPLOY["ska-low-deploy: a merge to main"]
    HF["helmfile.yaml.gotmpl<br/>environments.low-aa.values[0]"]
    VER["version<br/>32.6.0-dev.ce95b739b"]
    TMREF["telmodel source<br/>ska-low-tmdata?2026.10.21<br/>datasets: aa1, aa2, stations/sX-Y"]
    CFG["config/config-low-aa.yaml<br/>device packing, 4 subarrays"]
    VAL["values/low-aa/north.yaml, south.yaml<br/>CBF links, DAQ IPs, TPM hardware"]
    COMMON["values/common, *-skaffold,<br/>*-dm, *-alerts values"]
    SUBM["templates/submodule-config.yaml<br/>helmfile-templates commit per version"]
  end

  subgraph LOW["ska-low umbrella chart"]
    CHART["Chart.yaml dependencies<br/>component chart versions,<br/>tags north or south"]
    LVAL["values.yaml<br/>image tags, defaults"]
  end

  subgraph BUILT["What gets deployed"]
    COMP["Component charts<br/>e.g. ska-low-mccs-spshw 19.0.0"]
    IMG["Container images<br/>artefact.skao.int/ska-low-mccs-spshw:19.0.0"]
    TPMFW["TPM FPGA firmware 13.1.0<br/>baked into the spshw image"]
    CBFFW["CBF firmware corr 2.0.3,<br/>pst 2.0.1, pss 1.0.0<br/>downloaded by cbf-proc at run time"]
    TMPL["ska-low-helmfile-templates<br/>MCCS device config per station"]
    REL["helmfile sync<br/>ska-low-north, ska-low-south,<br/>skaffold, dm, alerts releases"]
  end

  HF --> VER --> CHART --> COMP --> IMG --> TPMFW
  CHART --> LVAL --> IMG
  COMP --> CBFFW
  HF --> TMREF --> TMPL
  HF --> CFG --> TMPL
  SUBM --> TMPL
  TMPL --> REL
  VAL --> REL
  COMMON --> REL
  IMG --> REL

  E1(["event: release"]):::ev
  E2(["event: TPM firmware"]):::ev
  E3(["event: CBF firmware"]):::ev
  E4(["event: telmodel data,<br/>stations added or dropped"]):::ev
  E5(["event: config"]):::ev
  VER -.-> E1
  TPMFW -.-> E2
  CBFFW -.-> E3
  TMREF -.-> E4
  VAL -.-> E5
  CFG -.-> E5
  classDef ev fill:#fff3cd,stroke:#b58900
```

Production runs the version that `environments.low-aa.values[0].version` names. `skaffoldVersion` and `dmVersion`
follow it, whereas `alertsVersion` (0.1.0-dev.c0d1ab455) is pinned separately. The version selects the ska-low
umbrella chart, whose `Chart.yaml` pins each component chart and whose `values.yaml` pins most image tags. Firmware
enters by two routes: the TPM firmware is fixed when the spshw image is built, while the CBF firmware is a URL in the
cbf-proc chart, which the processor device downloads at run time. Meanwhile, the telmodel ref, the dataset list and
`config-low-aa.yaml` feed the helmfile templates that generate the MCCS station devices, and the per-cluster values
files override settings such as the CBF switch links and DAQ addresses. In the diagram, the dashed links show which
event `mccs_data_qa/deploy_history.py` makes from each source.

The table below lists what each source changes and whether the event script records it.

| Source in ska-low-deploy | What it changes | Event |
|---|---|---|
| `version` in the helmfile | Every component chart and image, so possibly firmware | `release`; also `TPM firmware` and `CBF firmware` when those move |
| telmodel `source` ref | Station wiring, delays, attenuation, positions, RFI mask, channeliser rounding | `telmodel data` (only when `tmdata/` files changed) |
| telmodel `datasets` list | Which stations get MCCS devices | `stations added` / `stations dropped` |
| `values/low-aa/north.yaml`, `south.yaml`, `config/config-low-aa.yaml` | Device properties, CBF switch links, DAQ IPs, TPM hardware versions | `config` (folded into the release event when the version also changes) |
| `values/common/*.yaml` (thresholds, resources), `*-skaffold`, `*-dm`, `*-alerts` values, `templates/submodule-config.yaml` | Alarm thresholds, infrastructure, data management, the helmfile-templates commit | Not tracked |

## 4. Production component versions (32.6.0-dev.ce95b739b)

The table gives each component's chart version from ska-low `charts/ska-low/Chart.yaml` and, where
`charts/ska-low/values.yaml` sets one, its image tag. For comparison, the 32.5.0 column shows the last ska-low release
tag.

| Component | Cluster | 32.6.0-dev.ce95b739b | 32.5.0 | Where it is pinned |
|---|---|---|---|---|
| ska-low (umbrella) | both | 32.6.0-dev.ce95b739b | 32.5.0 | ska-low-deploy `helmfile.yaml.gotmpl`, `environments.low-aa.values[0].version` |
| ska-low-mccs | north | 9.1.0 (image 9.1.0) | 8.2.0 | ska-low Chart.yaml; image in values.yaml `mccs_anchor` |
| ska-low-mccs-spshw | north | 19.0.0 (image 19.0.0) | 17.1.0 | ska-low Chart.yaml; image in values.yaml `spshw_anchor` |
| ska-low-mccs-daq | north | 10.2.2 (image 10.2.2) | 10.0.0 | ska-low Chart.yaml; image in values.yaml `daq_anchor` |
| ska-low-mccs-pasd | north | 9.0.4 (image 9.0.4) | 9.0.2 | ska-low Chart.yaml; image in values.yaml `pasd_anchor` |
| ska-low-bandpass-classification | north | 0.2.1 | 0.2.0 | ska-low Chart.yaml |
| ska-low-data-sync (`daq-data-sync`) | north | 0.2.0 | 0.2.0 | ska-low Chart.yaml (chart in the ska-low repo) |
| ska-sat-lmc | north | 1.3.0 | 0.9.2 | ska-low Chart.yaml |
| ska-low-itf-devices (UPS, PDU) | north | 0.2.0-dev.c4d444752 | 0.2.0-dev.c4d444752 | ska-low Chart.yaml |
| ska-low-wms | north | 0.2.2 | not present | ska-low Chart.yaml |
| ska-csp-lmc-low | south | 1.12.0 | 1.11.0 | ska-low Chart.yaml |
| ska-low-cbf | south | 6.0.0 | 2.3.2 | ska-low Chart.yaml |
| ska-low-cbf-proc | south | 1.0.0 | 0.22.0 | ska-low Chart.yaml |
| ska-low-cbf-conn | south | 2.3.0 | 2.3.0 | ska-low Chart.yaml |
| ska-low-cbf-tango-cnic | south | 1.0.0 | 0.7.0-dev.c4b2b9d9d | ska-low Chart.yaml |
| ska-low-cbf-neoconnector | south | "1.2.0, <2.0.0-0", disabled | 1.1.0 | ska-low Chart.yaml; `enabled: false` in values.yaml |
| TPM FPGA firmware | north | 13.1.0 | 10.0.0 and 12.0.0 | `FIRMWARE_VERSION` in `download_firmware.sh` of ska-low-mccs-spshw 19.0.0, run in its Dockerfile |
| CBF firmware, corr | south | 2.0.3 | 1.0.0 | `deviceDefaults.LowCbfProcessor.firmware_default_corr` in ska-low-cbf-proc 1.0.0 `values.yaml` |
| CBF firmware, pst | south | 2.0.1 | 1.0.6 | `firmware_default_pst`, same file |
| CBF firmware, pss | south | 1.0.0 | 0.1.2 | `firmware_default_pss`, same file |
| Telmodel data | both | ska-low-tmdata 2026.10.21 | n/a | ska-low-deploy helmfile, telmodel `source` |
| Helmfile templates | north | ska-low-helmfile-templates 80f85e64 | 80f85e64 | ska-low-deploy `templates/submodule-config.yaml` (`>=32.3.0-0`) |

Four points qualify the firmware and image rows:

* At 32.5.0, spshw 17.1.0 bundled two TPM firmware builds, and each TPM loaded one according to its BIOS version:
  10.0.0 for BIOS below 1.0.0 and 12.0.0 otherwise. In contrast, spshw 19.0.0 (SKB-1699) bundles only 13.1.0 and drops
  support for TPMs with BIOS older than 1.0.0. Firmware 13.x counts frames from the TAI2000 epoch and sends the 51-bit
  SPEAD (Streaming Protocol for Exchange of Astronomical Data) timestamp that DAQ 10.1.0 and later decode, which is why
  DAQ moved to 10.2.2 in the same change.
* `values/low-aa/north.yaml` gives every `MccsTile` the defaults `BiosVersion: 1.0.0` and `HardwareVersion: v2.0.5b`,
  then overrides `HardwareVersion` to v2.0.7b for 96 tiles and to v2.0.1a for 8 (S9-2 tpm10–16 and S10-6 tpm15).
* Neither the ska-low values nor `values/low-aa/south.yaml` override the CBF firmware, so production runs the
  cbf-proc chart defaults. At 32.5.0, the same defaults sat under `firmware_default_versions` in cbf-proc 0.22.0.
* Some images differ from their chart's default. For example, ska-low values override the TMC subarray node
  (SKB-1742) and the transducer (SKB-1716), and `values/low-aa/south.yaml` overrides the OSO OET UI.
