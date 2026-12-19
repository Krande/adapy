// Capturing the three.js viewport as an image (screenshots and animation frames): the camera a
// capture renders through.
import * as THREE from "three";

/** A copy of the view camera with another aspect ratio, so the live camera is untouched. */
export function cameraForAspect(camera: THREE.Camera, aspect: number): THREE.Camera {
    const cam = camera.clone();
    if (cam instanceof THREE.PerspectiveCamera) {
        cam.aspect = aspect;
        cam.updateProjectionMatrix();
    } else if (cam instanceof THREE.OrthographicCamera) {
        // Keep the vertical extent, widen / narrow the horizontal one around its centre.
        const cx = (cam.left + cam.right) / 2;
        const halfH = (cam.top - cam.bottom) / 2;
        cam.left = cx - halfH * aspect;
        cam.right = cx + halfH * aspect;
        cam.updateProjectionMatrix();
    }
    return cam;
}
