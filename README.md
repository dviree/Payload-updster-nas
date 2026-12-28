# VIREE VI på NAS

Docker-tjänsten följer [dviree/VIREE-VI](https://github.com/dviree/VIREE-VI) via main/repo.json. Den kontrollerar var 15:e sekund efter varje försök. GitHub och Payload Managers cache kan fördröja uppdateringen. En release som saknas i katalogen installeras först när katalogen uppdaterats.

## Installation

Installera VIREE VI en gång via Payload Manager från https://raw.githubusercontent.com/dviree/VIREE-VI/main/repo.json och kontrollera att NAS:en når Payload Manager på port 8084. Använd endast i ett betrott lokalt nätverk. Tjänsten använder HTTP lokalt och behöver inga inkommande portar.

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
- Vid en nyare version uppdateras katalogen. URL, version och SHA-256 måste stämma med GitHub. Payload Manager laddar ned och verifierar filen. Tjänsten läser därefter tillbaka installerad version.
- Ingen process stoppas eller startas. En redan körande kopia kan fortsätta tills nästa laddning. Tjänsten ändrar inga inställningar för autostart eller VIREE VI.
- Om konsolen är offline görs nya försök automatiskt. Loggen visar statusändringar. Tider anges i UTC.
- Testa lokalt med `python3 -m unittest -v`. Testerna simulerar konsolen och GitHub.

## Webhook via GitHub Actions och ntfy

Workflow-filen notify-nas.yml i dviree/VIREE-VI skickar ordet `check` till den publika kanalen `dviree-viree-vi-catalog` på ntfy.sh vid publicerad release och när repo.json ändras på main. NAS:en lyssnar via utgående HTTPS. Ingen inkommande port krävs. Vem som helst kan skicka en signal, men den kan bara tidigarelägga en vanlig kontroll. Ingen URL, version eller kod tas från signalen. Kontroller startar med minst fem sekunders mellanrum.

Testa med Actions → Notify NAS updater → Run workflow i VIREE-VI. Följ loggen efter "Release signal received". GitHub Actions kan köa körningar och händelser från GITHUB_TOKEN kan utebli. Den ordinarie kontrollen fortsätter även utan signal.

Efter ett lyckat Build XML på main skickas också en signal. NAS:en kontrollerar även GitHubs Contents API vid start och därefter med minst 90 sekunders mellanrum. Payload Managers katalog måste matcha före installation.
