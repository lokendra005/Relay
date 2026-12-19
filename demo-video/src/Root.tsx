import React from 'react';
import {Composition} from 'remotion';
import {Scene, Full} from './Scene';
import data from './data.json';
import {Thumbnail} from './Thumbnail';

// One composition per scene (rendered to separate files, then joined), plus the whole film for previewing.
export const Root: React.FC = () => (
  <>
    {data.scenes.map((s, i) => (
      <Composition key={s.name} id={`scene-${i}-${s.name}`} component={Scene} defaultProps={{index: i}}
        durationInFrames={Math.round(s.dur * data.fps)} fps={data.fps} width={data.width} height={data.height} />
    ))}
    <Composition id="full" component={Full} durationInFrames={Math.round(data.duration * data.fps)}
      fps={data.fps} width={data.width} height={data.height} />
    <Composition id="thumbnail" component={Thumbnail} durationInFrames={1} fps={data.fps} width={data.width} height={data.height} />
  </>
);
