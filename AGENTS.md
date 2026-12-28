# AGENTS.md — Spotifree

## Motion UI

Antes de añadir o cambiar cualquier animación o transición, lee `docs/motion-ui.md` y sigue sus reglas. En resumen:

- Nombra el movimiento que buscas: **crossfade**, **shared element**, **magnification** o **blur**. Si no encaja en ninguno, probablemente sobra.
- Primera opción: **View Transitions API** nativa + CSS, cero dependencias pesadas.
- Anima solo `transform` y `opacity` (`filter: blur` con moderación). Nada de `width`, `height`, `top` o `left`.
- Duraciones: `150–250 ms` micro-interacciones, `240–420 ms` transiciones de vista. Nunca más de `500 ms`.
- Respeta `prefers-reduced-motion` y el botón **Motion** (`html[data-motion="reduced"]`); todo debe funcionar sin animación.
- Antes de darla por buena, pasa la checklist de `docs/motion-ui.md`: sin CLS, interrumpible y con propósito claro.
