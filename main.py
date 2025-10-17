import os
import requests
from tqdm import tqdm
import pylrc
import json
import asyncio
from datetime import datetime, timezone, timedelta

from PIL import Image
from multiprocessing import Pool, Manager
from mutagen.easyid3 import EasyID3
from mutagen.id3 import APIC, SYLT, Encoding, ID3
from mutagen.flac import Picture, FLAC
from pydub import AudioSegment
from pycloudmusic import Music163Api


def make_valid(filename):
    # Make a filename valid in different OSs
    f = filename.replace(":", "_")
    f = f.replace("/", "_")
    f = f.replace("<", "_")
    f = f.replace(">", "_")
    f = f.replace("'", "_")
    f = f.replace("\\", "_")
    f = f.replace("|", "_")
    f = f.replace("?", "_")
    f = f.replace("*", "_")
    f = f.replace(" ", "_")
    f = f.replace(".", "")
    return f


def lyric_file_to_text(filename):
    lrc_file = open(filename, "r", encoding="utf-8")
    lrc_string = "".join(lrc_file.readlines())
    lrc_file.close()
    subs = pylrc.parse(lrc_string)
    ret = []
    for sub in subs:
        time = int(sub.time * 1000)
        text = sub.text
        ret.append((text, time))
    return ret


def update_downloaded_albums(queue, directory, mutex):
    while 1:
        album_name = queue.get()
        # Final queue element, guaranteed to happen after all maps completed
        if album_name == None:
            break
        try:
            with mutex:
                with open(
                    directory + "completed_albums.json", "r", encoding="utf8"
                ) as f:
                    completed_albums = json.load(f)
        except:
            completed_albums = []
        completed_albums.append(album_name)
        with mutex:
            with open(directory + "completed_albums.json", "w+", encoding="utf8") as f:
                json.dump(completed_albums, f)


def fill_metadata(
    filename,
    filetype,
    album,
    title,
    artist,
    date,
    tracknumber,
    albumcover,
    songlyricpath,
):
    if filetype == ".mp3":
        file = EasyID3(filename)
    else:
        file = FLAC(filename)

    file["album"] = album
    file["title"] = title
    file["albumartist"] = "塞壬唱片-MSR"
    file["artist"] = "; ".join(artist)
    file["tracknumber"] = str(tracknumber + 1)
    if date is not None:
        file["date"] = date
    file.save()

    if filetype == ".mp3":
        file = ID3(filename)
        file.add(
            APIC(
                mime="image/png",
                type=3,
                desc="Cover",
                data=open(albumcover, "rb").read(),
            )
        )
        # Read and add lyrics
        if songlyricpath != None:
            sylt = lyric_file_to_text(songlyricpath)
            file.setall(
                "SYLT",
                [SYLT(encoding=Encoding.UTF8, lang="eng", format=2, type=1, text=sylt)],
            )
        file.save()
    else:
        image = Picture()
        image.type = 3
        image.desc = "Cover"
        image.mime = "image/png"
        with open(albumcover, "rb") as f:
            image.data = f.read()
        with Image.open(albumcover) as imagePil:
            image.width, image.height = imagePil.size
            image.depth = 24
        file.add_picture(image)
        # Read and add lyrics
        if songlyricpath != None:
            musiclrc = open(songlyricpath, "r", encoding="utf-8").read()
            file["lyrics"] = musiclrc
        file.save()

    return


def download_song(session, directory, name, url):
    source = session.get(url, stream=True)
    filename = directory + "/" + make_valid(name)
    filetype = ""

    if source.headers["content-type"] == "audio/mpeg":
        filename += ".mp3"
        filetype = ".mp3"
    else:
        filename += ".wav"

    # Download song
    total = int(source.headers.get("content-length", 0))
    with open(filename, "w+b") as f, tqdm(
        desc=name,
        total=total,
        unit="iB",
        unit_scale=True,
        unit_divisor=1024,
    ) as bar:
        for data in source.iter_content(chunk_size=1024):
            size = f.write(data)
            bar.update(size)

    # If file is .wav then export to .flac
    if source.headers["content-type"] != "audio/mpeg":
        AudioSegment.from_wav(filename).export(
            directory + "/" + make_valid(name) + ".flac", format="flac"
        )
        os.remove(filename)
        filename = directory + "/" + make_valid(name) + ".flac"
        filetype = ".flac"

    return filename, filetype


def download_album(args):
    directory = args["directory"]
    session = args["session"]
    queue = args["queue"]
    mutex = args["mutex"]

    album_cid = args["cid"]
    album_name = args["name"]
    album_date = args["date"]
    album_coverUrl = args["coverUrl"]
    album_url = (
        "https://monster-siren.hypergryph.com/api/album/" + album_cid + "/detail"
    )

    try:
        with mutex:
            with open(directory + "completed_albums.json", "r", encoding="utf8") as f:
                completed_albums = json.load(f)
    except:
        completed_albums = []

    if album_name in completed_albums:
        # If album is completed then skip
        print(f"Skipping downloaded album {album_name}")
        return

    try:
        os.mkdir(directory + make_valid(album_name))
    except:
        pass

    # Download album art
    with open(directory + make_valid(album_name) + "/cover.jpg", "w+b") as f:
        f.write(session.get(album_coverUrl).content)

    # Change album art from .jpg to .png
    cover = Image.open(directory + make_valid(album_name) + "/cover.jpg")
    cover.save(directory + make_valid(album_name) + "/cover.png")
    os.remove(directory + make_valid(album_name) + "/cover.jpg")

    songs = session.get(album_url, headers={"Accept": "application/json"}).json()[
        "data"
    ]["songs"]
    for song_track_number, song in enumerate(songs):
        # Get song details
        song_cid = song["cid"]
        song_name = song["name"]
        song_artists = song["artistes"]
        song_url = "https://monster-siren.hypergryph.com/api/song/" + song_cid
        song_detail = session.get(
            song_url, headers={"Accept": "application/json"}
        ).json()["data"]
        song_lyricUrl = song_detail["lyricUrl"]
        song_sourceUrl = song_detail["sourceUrl"]

        # Download lyric
        if song_lyricUrl != None:
            songlyricpath = (
                directory
                + make_valid(album_name)
                + "/"
                + make_valid(song_name)
                + ".lrc"
            )
            with open(songlyricpath, "w+b") as f:
                f.write(session.get(song_lyricUrl).content)
        else:
            songlyricpath = None

        # Download song and fill out metadata
        filename, filetype = download_song(
            session=session,
            directory=directory + make_valid(album_name),
            name=song_name,
            url=song_sourceUrl,
        )

        global _global_metadata_map
        metadata_artists = _global_metadata_map.get(song_name)
        if (
            metadata_artists
            and isinstance(metadata_artists, list)
            and len(metadata_artists) > 0
        ):
            song_artists = metadata_artists

        fill_metadata(
            filename=filename,
            filetype=filetype,
            album=album_name,
            title=song_name,
            artist=song_artists,
            date=album_date,
            tracknumber=song_track_number,
            albumcover=directory + make_valid(album_name) + "/cover.png",
            songlyricpath=songlyricpath,
        )

    # Mark album as finished
    queue.put(album_name)

    return


def initialize_metadata(shared_metadata_map):
    global _global_metadata_map
    _global_metadata_map = shared_metadata_map


def convert_timestamp_to_gmt8(timestamp):
    if timestamp > 0:
        timestamp_sec = timestamp / 1000
        dt_utc = datetime.fromtimestamp(timestamp_sec, tz=timezone.utc)
        gmt8_timezone = timezone(timedelta(hours=8))
        dt_gmt8 = dt_utc.astimezone(gmt8_timezone)
        return dt_gmt8.strftime("%Y-%m-%d")

    return None


async def main():
    directory = "./MonsterSiren/"
    session = requests.Session()
    manager = Manager()
    queue = manager.Queue()
    mutex = manager.Lock()

    musicapi = Music163Api()
    metadata_fetch_task = asyncio.create_task(musicapi.playlist(14035539126))

    try:
        os.mkdir(directory)
    except:
        pass

    metadata_set = await metadata_fetch_task
    metadata_map = {}
    album_date_map = {}
    for metadata in metadata_set:
        if (
            hasattr(metadata, "name")
            and isinstance(metadata.name, list)
            and len(metadata.name) > 0
            and hasattr(metadata, "artist")
            and isinstance(metadata.artist, list)
            and len(metadata.artist) > 0
        ):
            metadata_map[metadata.name[0]] = [
                artist_info["name"] for artist_info in metadata.artist
            ]
        if hasattr(metadata, "album_data") and isinstance(metadata.album_data, dict):
            if metadata.album_data["name"] not in album_date_map:
                album_date_map[metadata.album_data["name"]] = 0
            if hasattr(metadata, "publish_time") and isinstance(
                metadata.publish_time, int
            ):
                album_date_map[metadata.album_data["name"]] = max(
                    album_date_map[metadata.album_data["name"]], metadata.publish_time
                )

    # Get all albums
    albums = session.get(
        "https://monster-siren.hypergryph.com/api/albums",
        headers={"Accept": "application/json"},
    ).json()["data"]
    for album in albums:
        album["name"] = album["name"].strip()
        if album["name"] == "A Toda Vela":
            album["name"] = "出苍白海OST"
        elif album["name"] == "冬隐归路OST":
            album["name"] = "明日方舟：冬隐归路OST"
        elif album["name"] == "冉冉升起，直播新星":
            album["name"] = "最后的全能系美少女！主播U的每日泰拉分享 (真没跑路)"
        elif album["name"] == "8-bit弹雨与断罪之拳":
            album["name"] = "狂弹要塞！罗德大兵集结"
        elif album["name"] == "2022明日方舟音律联觉-灯下定影原声EP":
            album["name"] = "音律联觉-灯下定影原声EP"
        elif album["name"] == "Operation Pine Soot":
            album["name"] = "危机合约松烟行动OST"
        elif album["name"] == "危机合约黄铁·利刃·燃灰OST":
            album["name"] = "危机合约 黄铁·利刃·燃灰OST"
        elif album["name"] == "Operation Barrenland":
            album["name"] = "Operation Barrenland (W&W Soundtrack Mix)"
        elif album["name"] == "焰烬曙明OST":
            album["name"] = "明日方舟：焰烬曙明OST"
        album["directory"] = directory
        album["session"] = session
        album["queue"] = queue
        album["mutex"] = mutex
        album["date"] = convert_timestamp_to_gmt8(album_date_map[album["name"]])

    with Pool(
        maxtasksperchild=1, initializer=initialize_metadata, initargs=(metadata_map,)
    ) as pool:
        pool.apply_async(update_downloaded_albums, (queue, directory, mutex))
        pool.map(download_album, albums)
        queue.put(None)
        pool.close()
        pool.join()

    return


if __name__ == "__main__":
    asyncio.run(main())
