#!/usr/bin/env python3
"""Pilot animatic v1 assembler.

Builds the full 65-line dialogue animatic:
- covered lines (viseme shot of record): shot video (scaled to 1280x960 canvas) + line audio
- uncovered lines (Dara/Barbara): labeled text-coverage card + line audio
- pause_after_s rides as a silent tail hold on each line clip
Outputs per-scene MP4s + the full assembly into library/series/pilot/edit/animatic-v1/,
plus a QA CSV. 12fps, H264 CRF 20, AAC 44.1k stereo.
"""
import json, os, subprocess, textwrap, sys
from PIL import Image, ImageDraw, ImageFont

ROOT = '/home/ubuntu/think-tank'
OUT = os.path.join(ROOT, 'library/series/pilot/edit/animatic-v1')
TMP = '/tmp/opencode/assembly'
W, H = 1280, 960
FPS = 12
FONT = '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
FONTB = '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'

os.makedirs(OUT, exist_ok=True)
os.makedirs(os.path.join(TMP, 'cards'), exist_ok=True)
os.makedirs(os.path.join(TMP, 'clips'), exist_ok=True)

def probe(path):
    o = subprocess.run(['ffprobe','-v','error','-count_frames','-select_streams','v:0',
        '-show_entries','stream=width,height,nb_read_frames','-of','csv=p=0',path],
        capture_output=True,text=True).stdout.strip()
    parts=o.split(',')
    return int(parts[0]), int(parts[1]), int(parts[2]) if len(parts)>2 else 0

def adur(path):
    o = subprocess.run(['ffprobe','-v','error','-show_entries','format=duration',
        '-of','csv=p=0',path],capture_output=True,text=True).stdout.strip()
    return float(o)

def make_card(e):
    s,o,ch = e['scene'], e['order'], e['character']
    png = os.path.join(TMP,'cards','card-s%dn%02d.png'%(s,o))
    img = Image.new('RGB',(W,H),(16,18,22))
    dr = ImageDraw.Draw(img)
    f_sp = ImageFont.truetype(FONTB, 40)
    f_tx = ImageFont.truetype(FONT, 38)
    f_sm = ImageFont.truetype(FONT, 24)
    dr.text((90,70), ch.upper(), font=f_sp, fill=(200,205,212))
    dr.line((90,140,W-90,140), fill=(60,66,74), width=2)
    lines = textwrap.wrap(e['line'], width=44)
    y = H//2 - (len(lines)*52)//2
    for ln in lines:
        dr.text((90,y), ln, font=f_tx, fill=(240,242,246))
        y += 52
    dr.text((90,H-110), 'scene %d - order %d' % (s,o), font=f_sm, fill=(120,126,134))
    dr.text((W-460,H-110), 'COVERAGE CARD (animatic v1)', font=f_sm, fill=(120,126,134))
    img.save(png)
    return png

def build_clip(idx, e, video, vframes, out_name):
    """video: path of shot mp4 or card png; vframes: 0 for cards."""
    ad = adur(os.path.join(ROOT,'library',e['audio']))
    total = ad + float(e.get('pause_after_s') or 0)
    out = os.path.join(TMP,'clips',out_name)
    pad = max(0.0, total*FPS - vframes)/FPS if vframes else None
    vf = 'scale=%d:%d:flags=lanczos'% (W,H)
    if vframes and pad > 0.005:
        vf += ',tpad=stop_mode=clone:stop_duration=%.4f' % pad
    vf += ',fps=%d,format=yuv420p' % FPS
    cmd = ['ffmpeg','-y','-v','error']
    if vframes:
        cmd += ['-i', video]
    else:
        cmd += ['-loop','1','-framerate',str(FPS),'-i', video]
    cmd += ['-i', os.path.join(ROOT,'library',e['audio']),
            '-vf', vf,
            '-af','apad',
            '-map','0:v','-map','1:a',
            '-c:v','libx264','-preset','medium','-crf','20',
            '-c:a','aac','-ar','44100','-ac','2','-b:a','96k',
            '-movflags','+faststart',
            '-t','%.4f'%total, out]
    subprocess.run(cmd, check=True)
    return out, ad, total

def main():
    dl = json.load(open(os.path.join(ROOT,'library/series/pilot/dialogue-audio.json')))
    qa = open(os.path.join(TMP,'qa.csv'),'w')
    qa.write('scene,order,character,covered,video_src,frames_in,frames_out,audio_s,total_s,file\n')
    scenes = {}
    full = []
    for idx,e in enumerate(dl):
        s,o,ch = e['scene'],e['order'],e['character']
        tag = 's%dn%02d' % (s,o)
        char = 'milo' if ch=='Milo' else ('priya' if ch=='Priya' else None)
        shot = None
        if char:
            p = os.path.join(ROOT,'library/series/pilot/animatic/viseme-shot-%s-%s.mp4'%(tag,char))
            if os.path.exists(p): shot = p
        if tag=='s1n01':
            p = os.path.join(ROOT,'library/series/pilot/animatic/viseme-shot-s1n01-v3.mp4')
            if os.path.exists(p): shot = p
        if shot:
            w,h,fr = probe(shot)
            clip,ads,tot = build_clip(idx,e,shot,fr,'clip-%s.mp4'%tag)
            src,covered = os.path.basename(shot), 'yes'
        else:
            png = make_card(e)
            clip,ads,tot = build_clip(idx,e,png,0,'clip-%s.mp4'%tag)
            src,covered = 'CARD', 'no'
        # verify
        _,_,fo = probe(clip)
        scenes.setdefault(s,[]).append(clip)
        full.append(clip)
        qa.write('%d,%d,%s,%s,%s,%s,%d,%.3f,%.3f,clip-%s.mp4\n'%(s,o,ch,covered,src,'-' if not shot else fr,fo,ads,tot,tag))
    qa.close()
    # concat per scene
    for s in sorted(scenes):
        lst = os.path.join(TMP,'scene%d.txt'%s)
        with open(lst,'w') as f:
            for c in scenes[s]:
                f.write("file '%s'\n"%c)
        out = os.path.join(OUT,'scene-%d-animatic-v1.mp4'%s)
        subprocess.run(['ffmpeg','-y','-v','error','-f','concat','-safe','0','-i',lst,
            '-c','copy',out],check=True)
    lst = os.path.join(TMP,'full.txt')
    with open(lst,'w') as f:
        for c in full:
            f.write("file '%s'\n"%c)
    out = os.path.join(OUT,'pilot-animatic-v1.mp4')
    subprocess.run(['ffmpeg','-y','-v','error','-f','concat','-safe','0','-i',lst,
        '-c','copy',out],check=True)
    print('done', len(full), 'clips;', len(scenes), 'scenes')

if __name__=='__main__':
    main()
