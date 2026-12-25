import * as THREE from "three";

// Creates a ShaderMaterial that renders points as circular, shaded sphere impostors.
// It supports both screen-space sizing (pointSize in pixels) and absolute world-space sizing
// via uniforms. When uWorldSize is true, the shader converts a world-space diameter (uWorldPointSize)
// into pixels using the camera FOV and viewport height.
export function createSphericalPointMaterial(params: {
    pointSize: number;
    color?: THREE.Color | number | string;
    opacity?: number;
    useVertexColors?: boolean;
    depthTest?: boolean;
    depthWrite?: boolean;
}): THREE.ShaderMaterial {
    const {
        pointSize,
        color = 0xffffff,
        opacity = 1.0,
        useVertexColors = false,
        depthTest = true,
        depthWrite = true,
    } = params;

    const uColor = new THREE.Color(color as any);

    const vertex = `
        precision mediump float;
        #include <common>
        #ifdef USE_COLOR
        #include <color_pars_vertex>
        #endif
        #include <morphtarget_pars_vertex>
        #ifdef USE_SELECTION
        attribute float sel;
        varying float vSel;
        #endif
        uniform float pointSize; // screen-space size (pixels)
        uniform bool uWorldSize; // toggle for absolute sizing
        uniform float uWorldPointSize; // world-space diameter
        uniform float uFov; // degrees
        uniform float uViewportHeight; // pixels
        void main() {
            vec3 transformed = position;
            #include <morphtarget_vertex>
            vec4 mvPosition = modelViewMatrix * vec4(transformed, 1.0);
            gl_Position = projectionMatrix * mvPosition;

            float pixelSize = pointSize;
            if (uWorldSize) {
                // World diameter to pixels: pixels per world unit from the projection (P[1][1] is
                // 1 / tan(fov / 2) in perspective, 1 / half-height in an orthographic view), over the
                // depth in perspective (w = -z) and over 1 in an orthographic view, where a point keeps
                // its size at any depth. GpuPointPicker sizes its points the same way.
                pixelSize = uWorldPointSize * projectionMatrix[1][1] * 0.5 * uViewportHeight / max(gl_Position.w, 0.1); // Prevent division by tiny numbers
                pixelSize = min(pixelSize, 1000.0); // Cap maximum point size
            }
            gl_PointSize = pixelSize;

            #ifdef USE_COLOR
            #include <color_vertex>
            #endif

            #ifdef USE_SELECTION
            vSel = sel;
            #endif
        }
    `;

    const fragment = `
        precision mediump float;
        #include <common>
        #ifdef USE_COLOR
        #include <color_pars_fragment>
        #endif
        #ifdef USE_SELECTION
        varying float vSel;
        uniform vec3 uSelColor;
        #endif
        uniform vec3 uColor;
        uniform float uOpacity;
        void main() {
            // gl_PointCoord in [0,1]; remap to [-1,1] for a unit disk
            vec2 p = gl_PointCoord * 2.0 - 1.0;
            float r2 = dot(p, p);
            if (r2 > 1.0) discard; // circular mask

            // Approximate a 3D sphere normal for simple lighting
            float z = sqrt(1.0 - r2);
            vec3 normal = normalize(vec3(p.x, p.y, z));

            // Simple directional light for spherical shading
            vec3 lightDir = normalize(vec3(0.3, 0.4, 1.0));
            float diff = clamp(dot(normal, lightDir), 0.0, 1.0);
            float ambient = 0.3;
            float lighting = ambient + 0.7 * diff;

            vec3 base = 
            #ifdef USE_COLOR
                vColor;
            #else
                uColor;
            #endif

            #ifdef USE_SELECTION
            vec3 finalBase = mix(base, uSelColor, step(0.5, vSel));
            #else
            vec3 finalBase = base;
            #endif

            vec3 col = finalBase * lighting;
            gl_FragColor = vec4(col, uOpacity);
            #include <tonemapping_fragment>
            #include <colorspace_fragment>
        }
    `;

    const mat = new THREE.ShaderMaterial({
        vertexShader: vertex,
        fragmentShader: fragment,
        uniforms: {
            pointSize: { value: pointSize },
            uWorldSize: { value: false },
            uWorldPointSize: { value: 1.0 },
            uFov: { value: 50.0 },
            uViewportHeight: { value: 800.0 },
            uColor: { value: uColor },
            uOpacity: { value: opacity },
            uSelColor: { value: new THREE.Color(1,1,1) },
        },
        transparent: opacity < 1.0,
        depthTest,
        depthWrite,
    });

    if (useVertexColors) {
        mat.defines = { ...(mat.defines || {}), USE_COLOR: 1 } as any;
    }

    return mat;
}

export function enablePointSelectionMask(points: THREE.Points, selColor: THREE.Color) {
    const geom = points.geometry as THREE.BufferGeometry;
    const mat = points.material as THREE.ShaderMaterial & { uniforms?: any, defines?: any };
    if (!mat || !(mat as any).isShaderMaterial) return;
    mat.defines = { ...(mat.defines || {}), USE_SELECTION: 1 } as any;
    // The colour object itself, not a copy: the selection's colour (utils/default_materials) is one
    // object that follows its setting, and the points follow it with it.
    if (mat.uniforms && mat.uniforms.uSelColor) {
        mat.uniforms.uSelColor.value = selColor;
    }
    mat.needsUpdate = true;
    // Ensure selection attribute exists and is correct size
    const pos = geom.getAttribute('position') as THREE.BufferAttribute;
    const count = pos ? pos.count : 0;
    let selAttr = geom.getAttribute('sel') as THREE.BufferAttribute | undefined;
    if (!selAttr || selAttr.count !== count) {
        const arr = new Float32Array(count);
        selAttr = new THREE.BufferAttribute(arr, 1);
        geom.setAttribute('sel', selAttr);
    }
}

export function clearPointSelectionMask(points: THREE.Points) {
    const geom = points.geometry as THREE.BufferGeometry;
    const posAttr = geom.getAttribute('position') as THREE.BufferAttribute | undefined;
    if (!posAttr) return;
    let selAttr = geom.getAttribute('sel') as THREE.BufferAttribute | undefined;
    if (!selAttr || selAttr.count !== posAttr.count) {
        selAttr = new THREE.BufferAttribute(new Float32Array(posAttr.count), 1);
        geom.setAttribute('sel', selAttr);
    } else {
        (selAttr.array as Float32Array).fill(0);
        selAttr.needsUpdate = true;
    }
}

// Replace a THREE.Points' material with the spherical impostor material, preserving color and size when possible.
export function applySphericalImpostor(points: THREE.Points, defaultSize: number) {
    const geom = points.geometry as THREE.BufferGeometry;

    // Decide if vertex colors exist and are meaningful (non-zero)
    const colorAttr = geom.getAttribute('color') as THREE.BufferAttribute | undefined;
    let hasVertexColors = false;
    if (colorAttr) {
        const arr = colorAttr.array as ArrayLike<number>;
        const len = colorAttr.itemSize * colorAttr.count; // usually 3 * N
        const step = Math.max(1, Math.floor((len / colorAttr.itemSize) / 1000)); // sample up to ~1000 vertices
        // Scan a subset for any non-zero color component
        outer: for (let i = 0; i < colorAttr.count; i += step) {
            const idx = i * colorAttr.itemSize;
            const r = arr[idx];
            const g = arr[idx + 1];
            const b = arr[idx + 2];
            if ((r ?? 0) > 0 || (g ?? 0) > 0 || (b ?? 0) > 0) {
                hasVertexColors = true;
                break outer;
            }
        }
    }

    // Extract size and color from existing material if possible
    let size = defaultSize;
    let baseColor: THREE.Color | number | string = 0xffffff;
    let opacity = 1.0;

    const mat = points.material as THREE.Material | THREE.Material[];

    const takeFrom = (m: THREE.Material) => {
        if ((m as any).isPointsMaterial) {
            const pm = m as THREE.PointsMaterial;
            size = (typeof pm.size === 'number') ? pm.size : size;
            baseColor = pm.color || baseColor;
            opacity = (typeof (pm as any).opacity === 'number') ? (pm as any).opacity : opacity;
        } else if ((m as any).isShaderMaterial) {
            const sm = m as THREE.ShaderMaterial & { uniforms?: any };
            if (sm.uniforms) {
                if (sm.uniforms.pointSize && typeof sm.uniforms.pointSize.value === 'number') {
                    size = sm.uniforms.pointSize.value;
                }
                if (sm.uniforms.uColor && sm.uniforms.uColor.value) {
                    baseColor = sm.uniforms.uColor.value;
                }
                if (sm.uniforms.uOpacity && typeof sm.uniforms.uOpacity.value === 'number') {
                    opacity = sm.uniforms.uOpacity.value;
                }
            }
        }
    };

    if (Array.isArray(mat)) mat.forEach(takeFrom); else if (mat) takeFrom(mat);

    // Create the spherical impostor material
    const sphereMat = createSphericalPointMaterial({
        pointSize: size,
        color: baseColor,
        opacity,
        useVertexColors: hasVertexColors,
        depthTest: true,
        depthWrite: true,
    });

    // Enable morph targets on material if geometry provides morph attributes
    const hasMorphs = !!geom.morphAttributes && Array.isArray(geom.morphAttributes.position) && geom.morphAttributes.position.length > 0;
    if (hasMorphs) {
        (sphereMat as any).morphTargets = true;
        sphereMat.needsUpdate = true;
    }

    points.material = sphereMat;
}
