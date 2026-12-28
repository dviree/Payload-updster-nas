# VIREE VI på NAS

Docker-tjänsten följer [dviree/VIREE-VI](https://github.com/dviree/VIREE-VI) via main/repo.json. Den kontrollerar var 15:e sekund efter varje försök. GitHubs cache kan fördröja uppdateringen. En release som saknas i katalogen installeras först när katalogen uppdaterats.

## Installation

Installera VIREE VI en gång via Payload Manager från https://raw.githubusercontent.com/dviree/VIREE-VI/main/repo.json och kontrollera att NAS:en når Payload Manager på port 8084 och PS5:ans FTP-server på port 2121 med anonym inloggning. FTP skickar data i klartext. Använd endast i ett betrott lokalt nätverk. Tjänsten använder HTTP lokalt och behöver inga inkommande portar.

Kör via SSH på NAS:en med Docker Compose och Git. Byt IP till konsolens adress.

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

- Enbart stabila versioner med tre siffror eller tal, t.ex. v2.0.56. Kräver exakt en matchande installation från dviree. Lokala ELF-filer hoppas över.
- NAS:en laddar ned VIREE_VI.elf från GitHub Releases till RAM och kontrollerar ELF-signatur och SHA-256 mot katalogen. Ingen lokal ELF-fil skapas. PS5:ans egen katalog behöver inte hinna ikapp.
- Uppdateraren använder /list_payloads för att hitta rätt installation. Den överför filen och meta.json via FTP, läser tillbaka tillfälliga filer, byter namn på dem och verifierar innehållet samt versionen. Befintlig ELF måste stämma med den gamla eller nya kontrollsumman. FTP-servern måste stödja namnbyte över befintlig fil.
- Filbytena sker separat. Vid avbrott mellan dem kan versionen tillfälligt vara fel. Nästa försök med samma utgåva kan slutföra bytet. Undvik samtidiga manuella installationer. Vid anslutningsfel kan tillfälliga .part-filer ligga kvar på PS5.
- Efter installation och vid ordinarie kontroller läser NAS:en VIREE VI:s webbstatus på port 4206. Om en äldre version körs och GTA VI rapporteras stängt två gånger med sex sekunders mellanrum, startar Payload Manager den verifierade installationen. Den nya processen tar över via VIREE VI:s inbyggda lås. Loggen visar "Verified active" när webbstatus bekräftar versionen. Vänta med att öppna spelet under bytet.
- Om webbstatus saknas eller VIREE VI är avstängd startas ingen ny process. Ett obekräftat startförsök upprepas tidigast efter tre minuter. Inställningar för autostart ändras inte.
- Om konsolen är offline görs nya försök automatiskt. Loggen visar statusändringar. Tider anges i UTC.
- Testa lokalt med `python3 -m unittest -v`. Testerna simulerar konsolen och GitHub.

## Webhook via GitHub Actions och ntfy

Workflow-filen notify-nas.yml i dviree/VIREE-VI skickar ordet `check` till den publika kanalen `dviree-viree-vi-catalog` på ntfy.sh vid publicerad release och när repo.json ändras på main. NAS:en lyssnar via utgående HTTPS. Ingen inkommande port krävs. Vem som helst kan skicka en signal, men den kan bara tidigarelägga en vanlig kontroll. Ingen URL, version eller kod tas från signalen. Kontroller startar med minst fem sekunders mellanrum.

Testa med Actions → Notify NAS updater → Run workflow i VIREE-VI. Följ loggen efter "Release signal received". GitHub Actions kan köa körningar och händelser från GITHUB_TOKEN kan utebli. Den ordinarie kontrollen fortsätter även utan signal.

Efter ett lyckat Build XML på main skickas också en signal. NAS:en kontrollerar även GitHubs Contents API vid start och därefter med minst 90 sekunders mellanrum.
