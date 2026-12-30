# VIREE VI och FruitBasket Port på NAS

Docker-tjänsten följer [dviree/VIREE-VI](https://github.com/dviree/VIREE-VI) och [dviree/FruitBasket-port](https://github.com/dviree/FruitBasket-port) via respektive repo.json. Den kontrollerar var 15:e sekund efter varje försök. GitHubs cache kan fördröja uppdateringen. En release som saknas i katalogen installeras först när katalogen uppdaterats.

## Installation

Installera VIREE VI en gång via Payload Manager från https://raw.githubusercontent.com/dviree/VIREE-VI/main/repo.json och kontrollera att NAS:en når Payload Manager på port 8084 och PS5:ans FTP-server på port 2121 med anonym inloggning. FTP skickar data i klartext. Använd endast i ett betrott lokalt nätverk. Tjänsten använder HTTP lokalt och behöver inga inkommande portar.

För FruitBasket Port lägger du till [katalogen](https://raw.githubusercontent.com/dviree/FruitBasket-port/main/repo.json) i Payload Manager och installerar FruitBasket Port en gång. Använd just den adressen. Lokala kopior och andra källor ändras inte. VIREE VI:s webbstatus krävs även för porten. Varje paket har sin egen version, fil och kontrollsumma. För FruitBasket uppdateras endast FruitBasket-port.elf i Payload Manager. FGNG lämnas orört. Låt bli att uppdatera porten från spelmobilens butik, som kan ersätta den med originalet. Stäng av Menu in the phone i VIREE VI före första testet.

Befintlig installation på NAS

```sh
cd /volume2/docker/Payload-updster-nas &&
git pull --ff-only &&
docker compose up -d --build updater &&
docker compose logs --tail 20 updater
```

Ny installation med Docker Compose och Git. Byt IP till konsolens adress.

```sh
git clone https://github.com/dviree/Payload-updster-nas.git
cd Payload-updster-nas
echo 'PS5_HOST=192.168.1.100' > .env
docker compose up -d --build
docker compose logs -f --tail 20
```

Efter `git pull --ff-only` kör du `docker compose up -d --build` igen. Skriptet kopieras in i avbilden så att containern inte behöver läsa filer från NAS:ens delade mapp.

Ctrl+C avslutar loggvisningen. Kör `docker compose down` i samma mapp för att stoppa tjänsten.

## Beteende

- För FruitBasket stöds även portversioner som v0.3.10-port1 och v0.3.10-port2. Numren jämförs numeriskt. Katalogen uppdateras av portens GitHub Actions vid publicering. En utebliven första installation påverkar inte VIREE VI.
- VIREE VI följer enbart stabila versioner med tre siffror eller tal, t.ex. v2.0.56. Kräver exakt en matchande installation från dviree. Lokala ELF-filer hoppas över.
- NAS:en laddar ned VIREE_VI.elf eller FruitBasket-port.elf från GitHub Releases till RAM och kontrollerar ELF-signatur och SHA-256 mot katalogen. Ingen lokal ELF-fil skapas. PS5:ans egen katalog behöver inte hinna ikapp.
- Uppdateraren använder /list_payloads för att hitta rätt installation. Den överför filen och meta.json via FTP, läser tillbaka tillfälliga filer, byter namn på dem och verifierar innehållet samt versionen. Befintlig ELF måste stämma med den gamla eller nya kontrollsumman. FTP-servern måste stödja namnbyte över befintlig fil.
- Filbytena sker separat. Vid avbrott mellan dem kan versionen tillfälligt vara fel. Nästa försök med samma utgåva kan slutföra bytet. Undvik samtidiga manuella installationer. Vid anslutningsfel kan tillfälliga .part-filer ligga kvar på PS5.
- Låt VIREE VI:s webbgränssnitt på port 4206 vara på. När spelet rapporteras stängt sätter tjänsten auto_update=0 i VIREE VI via /api/config, läser tillbaka inställningen och väntar till nästa kontroll. Det gör NAS:en till ensam uppdaterare. Vill du återgå till inbyggda uppdateringar, stoppa containern före ändring till auto_update=1.
- Vid aktivt spel eller okänd webbstatus väntar tjänsten. Före filbytet kontrolleras spelstatus och inställningen igen. Om en äldre VIREE VI svarar väntar NAS:en sex sekunder, kontrollerar version, installationsplats, kontrollsumma och spelstatus och ber Payload Manager ladda den installerade versionen. Detta gäller även en redan installerad uppdatering. NAS:en kontrollerar aktiv version på port 4206 och väntar minst tre minuter mellan startförsöken. Ingen process tvångsstoppas. FruitBasket Port startas aldrig automatiskt. Om VIREE VI inte körs kan tjänsten inte verifiera spelstatus.
- Om konsolen är offline görs nya försök automatiskt. Loggen visar statusändringar. Tider anges i UTC.
- Testa lokalt med `python3 -m unittest -v`. Testerna simulerar konsolen och GitHub.

## Webhook för VIREE VI via GitHub Actions och ntfy

Workflow-filen notify-nas.yml i dviree/VIREE-VI skickar ordet `check` till den publika kanalen `dviree-viree-vi-catalog` på ntfy.sh vid publicerad release och när repo.json ändras på main. NAS:en lyssnar via utgående HTTPS. Ingen inkommande port krävs. Vem som helst kan skicka en signal, men den kan bara tidigarelägga en vanlig kontroll. Ingen URL, version eller kod tas från signalen. Kontroller startar med minst fem sekunders mellanrum.

Testa med Actions → Notify NAS updater → Run workflow i VIREE-VI. Följ loggen efter "Release signal received". GitHub Actions kan köa körningar och händelser från GITHUB_TOKEN kan utebli. Den ordinarie kontrollen fortsätter även utan signal.

Efter ett lyckat Build XML på main skickas också en signal. NAS:en kontrollerar även GitHubs Contents API vid start och därefter med minst 90 sekunders mellanrum.

## VIREE Apps på PS5

`app/VIREE_Apps.elf` är en vanlig ELF som körs i bakgrunden på PS5. När du startar den öppnas sidan i webbläsaren. Den försöker också lägga rutan **VIREE Apps** under Media. Knappen **Uppdatera** hämtar de senaste versionerna av VIREE VI och FruitBasket Port från GitHub och installerar dem om de saknas. **Starta** kör appen. Inget startas automatiskt.

1. Ladda ned [VIREE_Apps.elf](app/VIREE_Apps.elf) och lägg in den i Payload Manager.
2. Starta den. Sidan öppnas av sig själv. Adressen till mobilen visas i notisen (`http://PS5-IP:4207`).
3. Stäng sidan när du är klar. Öppna den igen genom att starta ELF:en igen eller via rutan under Media.

Saknas rutan under Media står felkoden längst ned på sidan. Payload Manager 0.6.5 eller nyare krävs, med Payload API påslaget. Den sköter nedladdning och kontroll av SHA-256. Sidan på port 4207 har ingen inloggning och kan nås av alla på det lokala nätverket.

Bygg med `make -C app PS5_PAYLOAD_SDK=/opt/ps5-payload-sdk`. Testa med `python3 -m unittest -v` i mappen `app` (kräver gcc).
