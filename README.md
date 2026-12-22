# DL24P Control Kit v2

Styr og aflæs en Atorch DL24P over Bluetooth fra Python, med menu, web-GUI, kommandolinje og MPPT.

## Kom i gang (macOS)

```bash
git clone https://github.com/sophusand/DL24-loadtester
cd DL24-loadtester
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python dl24_cli.py scan
```

Kræver Python 3.10 eller nyere. På macOS er adressen et langt UUID, ikke `AA:BB:...`.

## Test din DL24P først

v2 styrer helst med PX100-kommandoer, som sætter strømmen direkte. De er kun testet mod en
simulator, så kontrollér, at din enhed svarer på dem over Bluetooth:

```bash
python dl24_cli.py px100-test --address ADRESSE          # aflæser kun
python dl24_cli.py px100-test --address ADRESSE --write  # sætter også strømmen kort (load slukket)
```

Virker det ikke, så brug MPPT med `--buttons`. Så styres der med plus og minus, og skridtet er det
ciffer, markøren står på.

## Programmer

| Fil | Brug |
|---|---|
| `dl24_gui.py` | Web-GUI, normalt på http://127.0.0.1:8724 (adressen vises i terminalen) |
| `dl24_easy.py` | Menu i terminalen |
| `dl24_cli.py` | Kommandoer: `scan`, `monitor`, `on`, `off`, `set-current`, `mppt`, `px100-test` |
| `examples_mppt_cc.py` | Eksempel på at bruge biblioteket |

```bash
python dl24_cli.py monitor --address ADRESSE --csv test.csv
python dl24_cli.py off --address ADRESSE
python dl24_cli.py mppt --address ADRESSE --max-current 3 --max-power 50 --seconds 120
```

## MPPT

Sæt DL24P i **CC-mode** på selve enheden først. Programmet kan ikke aflæse, hvilken mode den står i.

1. Loaden slukkes, og tomgangsspændingen måles.
2. Strømmen starter på 0,10 A og ændres et skridt efter hver måling.
3. Falder effekten mere end deadband, vendes retningen.
4. Falder spændingen under 30 % af tomgang, sænkes strømmen hurtigt.

Loaden slukkes ved stop, Ctrl+C, fejl og for høj temperatur. Standardgrænserne er 5 A, 140 W og
75 °C. Sæt dem efter din kilde.

**Hold øje med loaden, når den kører.** Mistes Bluetooth-forbindelsen, eller går computeren ned, kan
programmet ikke slukke den. Sæt derfor også en cutoff-spænding på selve enheden.

En 3-faset generator skal have en ensretter foran, da DL24P kun kan belaste DC.

## Nyt i v2

- MPPT starter af sig selv og går ikke i stå inden for deadband.
- `on` og `off` tænder og slukker rigtigt i stedet for at toggle, og resultatet kontrolleres.
- MPPT slukker altid loaden og har grænser for strøm, effekt, temperatur og spænding.
- Målinger med forkert checksum og gamle målinger bliver ikke brugt.
- GUI'en har én fast forbindelse, så to jobs ikke kan køre samtidig, og grafen virker uden internet.
- Ctrl+C går tilbage til menuen.
- CSV-filer overskrives ikke. Kolonnerne er ændret: `time` og `setpoint_a` er nye, `crc_ok` er væk.
- `quick-on` og `quick-off` virker stadig, men er nu rigtig tænd og sluk.

## Test

```bash
pip install pytest
pytest
```

Testene kører mod en simuleret DL24P, så de kræver ingen hardware.

Protokollen er dokumenteret af [improwis.com](https://www.improwis.com/projects/sw_dl24/) og
[esphome-atorch-dl24](https://github.com/syssi/esphome-atorch-dl24).
