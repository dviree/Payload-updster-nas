# NAS Media för PS5

En medieapp för PS5 med filmer, serier, musik och bilder från NAS:en. Servern körs i Docker på NAS:en och PS5 visar den i sin inbyggda webbläsare. En liten ELF lägger ikonen "NAS Media" på hemskärmen. Tjänsten är fristående från uppdateraren.

## Installation

Byt sökväg till mappen med dina medier och IP till konsolens adress.

```sh
cd /volume2/docker/Payload-updster-nas/media
printf 'MEDIA_PATH=/volume1/media\nPS5_HOST=192.168.1.100\n' > .env
docker compose up -d --build
```

1. Öppna `http://NAS-IP:8380` på en dator eller mobil och kontrollera att biblioteket syns.
2. Starta ELF-laddaren på PS5 (port 9021).
3. Välj Inställningar → Lägg NAS Media på PS5:ans hemskärm.

ELF-filen kan också hämtas från `http://NAS-IP:8380/nas-media.elf` och köras via Payload Manager. Adressen du öppnar sidan med skrivs in i filen, så ge NAS:en en fast IP. Byts adressen installerar du om appen.

Containern läser medierna som användare 65534. Saknas behörighet, lägg till `PUID` och `PGID` i `.env` med en användare som får läsa mappen.

## Handkontroll

| Knapp | Bibliotek | Uppspelning |
| --- | --- | --- |
| Styrkors | Flytta | Vänster/höger spolar −10/+30 s, ner öppnar knappraden, upp lämnar den |
| ✕ | Välj | Spela/pausa eller välj knapp |
| ○ | Tillbaka | Tillbaka |
| L1/R1 | Byt sektion | −5/+5 min |
| L2/R2 | | Föregående/nästa |

## Filer

- Serier känns igen på `S01E02` eller `1x02` i filnamnet. Övriga videor blir filmer.
- Undertexter: `.srt` och `.vtt` med samma namn som filmen, t.ex. `Film.sv.srt`, samt textspår i filen. Bildbaserade undertexter (PGS, VobSub) stöds inte.
- Omslag: `Film.jpg`, `Film-poster.jpg` eller `poster.jpg`, `folder.jpg` och `cover.jpg` i filmens eller albumets mapp. Annars tas en bild ur filen.
- Biblioteket läses om var tionde minut. Medierna monteras skrivskyddade.

## Uppspelning

H.264 i MP4 spelas direkt. H.264 i t.ex. MKV packas om utan att bilden konverteras. Övrigt, och HEVC om webbläsaren saknar stöd, konverteras till H.264 i högst 1080p med processorn. 4K HEVC kan vara för tungt för många NAS:ar. Vid ompackning och konvertering blir ljudet stereo. HDR räknas om till SDR vid konvertering. Misslyckas uppspelningen provas nästa metod automatiskt.

## Säkerhet

Det finns ingen inloggning. Alla på det lokala nätverket kan se medierna. Öppna inte port 8380 mot internet.

## Utveckling

`python3 -m unittest -v` i den här mappen kräver ffmpeg. ELF-filen byggs med `make -C ps5 PS5_PAYLOAD_SDK=/opt/ps5-payload-sdk` och [ps5-payload-sdk](https://github.com/ps5-payload-dev/sdk). `ps5/main.c` bygger på [websrv](https://github.com/ps5-payload-dev/websrv) och har licensen GPLv3 eller senare. hls.js har licensen Apache 2.0, se `static/hls.LICENSE.txt`.
