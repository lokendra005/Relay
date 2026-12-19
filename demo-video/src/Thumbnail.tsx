import React from 'react';
import {AbsoluteFill, Img, staticFile} from 'remotion';
import data from './data.json';

// Thumbnail: a still captured from the real recorded run, with the title over it
export const Thumbnail: React.FC = () => (
  <AbsoluteFill style={{background: '#0b0e13', fontFamily: 'Inter, Arial, sans-serif', color: '#eef2f7'}}>
    <Img src={staticFile('stills/05_discrepancy.png')} style={{width: 1920, height: 1080, opacity: 0.55}} />
    <AbsoluteFill style={{background: 'linear-gradient(90deg, rgba(11,14,19,0.97) 0%, rgba(11,14,19,0.85) 48%, rgba(11,14,19,0.2) 100%)'}} />
    <AbsoluteFill style={{justifyContent: 'center', paddingLeft: 120}}>
      <div style={{fontSize: 40, letterSpacing: 14, fontWeight: 800, color: '#7dd3fc'}}>RELAY</div>
      <div style={{fontSize: 92, fontWeight: 800, lineHeight: 1.08, marginTop: 24, maxWidth: 1100}}>
        {data.facts.failed_calls} failed tool calls.<br /><span style={{color: '#f87171'}}>The outcome was still wrong.</span></div>
      <div style={{fontSize: 40, color: '#9aa6b5', marginTop: 36}}>Time travel for AI agents</div>
    </AbsoluteFill>
  </AbsoluteFill>
);
