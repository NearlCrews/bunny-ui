import {
  type EdgeLayer,
  extremityArrow,
  type FragmentLayer,
  layerFill,
} from "sigma/rendering";

/**
 * Fills a marker, and leaves a hole for an old radio, or gaps for an unknown
 * time. The shape itself stays whole, because names, lines, and the pointer
 * look for its edge.
 */
export function markerLayer(): FragmentLayer {
  const fill = layerFill();
  return {
    ...fill,
    name: "marker",
    attributes: [
      ...fill.attributes,
      {
        name: "a_hollow",
        size: 1,
        type: WebGL2RenderingContext.FLOAT,
        source: "hollow",
        defaultValue: 0,
      },
    ],
    glsl: `
      vec4 layer_marker(vec4 fill, float hollow) {
        if (hollow < 0.5) return fill;
        float depth = -context.sdf / context.inradiusFactor;
        float soft = context.aaWidth;
        float ring = 1.0 - smoothstep(-soft, soft, depth - 0.42 * context.shapeSize);
        if (hollow < 1.5) return vec4(fill.rgb, fill.a * ring);
        // A diamond has its corners on the axes, so its gaps are between them.
        vec2 side = abs(context.uv);
        float gap = context.inradiusFactor > 0.9
          ? min(side.x, side.y)
          : abs(side.x - side.y) * 0.7071;
        float dashed = ring * smoothstep(-soft, soft, gap - 0.16 * context.shapeSize);
        float dot = 1.0 - smoothstep(-soft, soft, length(context.uv) - 0.22 * context.shapeSize);
        return vec4(fill.rgb, fill.a * max(dashed, dot));
      }
    `,
  };
}

export function hollowArrow() {
  return {
    ...extremityArrow({ lengthRatio: 8, widthRatio: 6, margin: 8 }),
    name: "hollow_arrow",
    glsl: `
    float extremity_hollow_arrow(vec2 uv, float lengthRatio, float widthRatio) {
      float side = abs(uv.y) - widthRatio * 0.5 * (1.0 - max(0.0, uv.x) / lengthRatio);
      float distance = max(-uv.x, side);
      return max(distance, -distance - 0.65);
    }
  `,
  };
}

export function evidenceLayer(): EdgeLayer {
  return {
    name: "evidence",
    uniforms: [],
    attributes: [
      {
        name: "a_evidencePattern",
        size: 1,
        type: WebGL2RenderingContext.FLOAT,
        source: "evidencePattern",
        defaultValue: 0,
      },
    ],
    glsl: `
      vec4 layer_evidence(EdgeContext ctx) {
        if (v_evidencePattern < 0.5 || v_zone > 1.5) return v_color;
        float pixels = ctx.distanceFromSource * u_sizeRatio / u_correctionRatio;
        float alpha = 1.0;
        if (v_evidencePattern < 1.5) {
          float position = mod(pixels, 16.0);
          alpha = 1.0 - smoothstep(9.6, 10.4, position);
        } else if (v_evidencePattern < 2.5) {
          float position = mod(pixels, 18.0);
          alpha = max(1.0 - smoothstep(9.6, 10.4, position),
            smoothstep(12.6, 13.4, position) * (1.0 - smoothstep(14.6, 15.4, position)));
        } else if (v_evidencePattern < 3.5) {
          alpha = 1.0 - smoothstep(1.2, 1.8, mod(pixels, 7.0));
        } else {
          alpha = 1.0 - smoothstep(3.6, 4.4, mod(pixels, 10.0));
        }
        return vec4(v_color.rgb, v_color.a * alpha);
      }
    `,
  };
}
