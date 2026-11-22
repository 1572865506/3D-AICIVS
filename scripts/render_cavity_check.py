#!/usr/bin/env python3
"""渲染前台配置空腔检查图：摘要 + 地面投影空腔分布。"""
from __future__ import annotations
import json, math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'docs'/'cavity_check_frontend_2026-11.json'
OUT=ROOT/'docs'/'assets'/'cavity-check-frontend.png'
FONT='/System/Library/Fonts/STHeiti Medium.ttc'
F_T=ImageFont.truetype(FONT,30); F_H=ImageFont.truetype(FONT,17); F_B=ImageFont.truetype(FONT,13); F_S=ImageFont.truetype(FONT,11)
INK=(15,23,42); MUT=(71,85,105); ORANGE=(217,119,6); RED=(220,38,38); GRAY=(100,116,139); GREEN=(15,118,110); BG=(248,250,252)

def tx(d,xy,s,f,c=INK): d.text(xy,s,font=f,fill=c)
def rbox(d,x,y,w,h,title,lines,color):
 d.rounded_rectangle((x,y,x+w,y+h),radius=12,fill=(255,255,255),outline=color,width=2)
 tx(d,(x+14,y+10),title,F_H,INK); yy=y+38
 for line in lines: tx(d,(x+14,yy),line,F_B,MUT); yy+=18

def main():
 data=json.load(open(DATA)); cav=data['cavity']; prov=data.get('config') or {}
 img=Image.new('RGB',(1800,1000),BG); d=ImageDraw.Draw(img)
 tx(d,(40,28),'前台严格 A 空腔检查（14-SKU / 40HQ 内尺寸）',F_T,INK)
 tx(d,(42,72),'配置：UnifiedSolver STRICT_A · 内尺寸 12.029×2.330×2.655 · doorOpenStability='+str(prov.get('doorOpenStability')).lower()+' · 30s',F_B,MUT)
 # summary cards
 cats=cav.get('categories') or {}
 cards=[('总空腔',f"{cav['total']:.2f} m³",RED),('abandoned',f"{cats.get('STRATEGY_ABANDONED',0):.2f} m³",ORANGE),('物理不可用',f"{cats.get('PHYSICALLY_UNAVAILABLE',0):.2f} m³",GRAY),('空腔数',str(cav['count']),INK)]
 for i,(label,val,color) in enumerate(cards):
  x=40+i*210; y=120; w=190; h=78
  d.rounded_rectangle((x,y,x+w,y+h),radius=10,fill=(255,255,255),outline=(226,232,240),width=1)
  tx(d,(x+12,y+10),label,F_S,MUT); tx(d,(x+12,y+34),val,F_H,color)
 # result summary
 rbox(d,40,220,820,120,'本次结果',[
  f"放置 {data['placement_count']} / 2145 · 利用率 {data['utilization_pct']:.2f}%",
  f"Gate {data.get('delivery_gate')} · 封闭空腔 {cav.get('enclosed')}m³ · 隐藏 {cav.get('hidden')}m³",
  f"最大单腔 {cav.get('largest')}m³ · 微碎片聚合 {cav.get('aggregated')}m³",
 ],GREEN)
 # top list
 top=cav.get('top') or []
 lines=[]
 for i,c in enumerate(top[:7],1):
  dims=c.get('dims') or []
  lines.append(f"{i}. {c.get('volume_m3')}m³ · x{c['box'][0]:.2f}-{c['box'][3]:.2f} · {c.get('category','')}")
 rbox(d,40,360,820,300,'最大空腔（前 7）',lines,ORANGE)
 # floor plan
 x0,y0,w,h=900,220,850,440
 d.rounded_rectangle((x0,y0,x0+w,y0+h),radius=10,fill=(255,255,255),outline=(203,213,225),width=2)
 tx(d,(x0+14,y0+10),'空腔地面投影（x 长度 → / y 宽度 ↑）',F_H,INK)
 L,W=12.029,2.330
 px0,py0,px1,py1=x0+25,y0+60,x0+w-25,y0+h-40
 sx=(px1-px0)/L; sy=(py1-py0)/W
 d.rectangle((px0,py0,px1,py1),outline=(148,163,184),width=2)
 for i,c in enumerate(top):
  b=c['box']; cx0=px0+b[0]*sx; cy0=py1-b[4]*sy; cx1=px0+b[3]*sx; cy1=py1-b[1]*sy
  color=ORANGE if c.get('category')=='STRATEGY_ABANDONED' else GRAY
  d.rectangle((cx0,cy0,cx1,cy1),fill=color,outline=color)
  if i<4: tx(d,(cx0+2,cy0+2),str(c.get('volume_m3')),F_S,(255,255,255))
 d.line((px1,py0,px1,py1),fill=RED,width=3); tx(d,(px1-40,py0-18),'门端',F_S,RED)
 # verdict
 rbox(d,900,690,850,130,'检查结论',[
  '不合格：abandoned 空腔占比 68.4%，最大空腔在门端 0.306m 全高条带。',
  '同尺寸关闭门开稳定：总空腔 13.487m³ / abandoned 9.131m³，仍不合格。',
  '需先统一内尺寸+门开稳定配置，再处理门端/SKU-02/SKU-14 未装。',
 ],RED)
 tx(d,(42,700),'说明：空腔来自 metrics.geometry_qa.cavities；地面投影用 top 空腔，非完整 3D 体素。',F_S,MUT)
 tx(d,(42,725),'数据：docs/cavity_check_frontend_2026-11.json；求解器 UnifiedSolver STRICT_A。',F_S,MUT)
 OUT.parent.mkdir(parents=True,exist_ok=True); img.save(OUT,'PNG'); print(OUT)

if __name__=='__main__': main()
