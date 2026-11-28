"""OpenGL renderer for spectrum.py (moderngl).

Per frame the GPU draws:  background texture  ->  spectrum (bars / line fill / peak marks)  ->  UI texture.
The background (grid + axis labels) and the UI (all text, EQ curve, buttons, menus, help) are drawn by
pygame on the CPU into surfaces, but only re-uploaded when they change; the spectrum itself is drawn by
the GPU every frame from a few small arrays.

headless=True renders into an off-screen framebuffer of a standalone context and copies the picture into
the pygame display surface (used by the test suite with SDL's dummy video driver).
"""
import moderngl
import numpy as np
import pygame

_VS_RECT = """
#version 330
uniform vec2 size;
in vec2 corner;                  // unit quad corner (0..1)
in vec4 rect;                    // per instance: x0, y0, x1, y1 in pixels, top-left origin
in vec4 color;
out vec4 v_color;
void main() {
    vec2 p = mix(rect.xy, rect.zw, corner);
    gl_Position = vec4(p.x / size.x * 2.0 - 1.0, 1.0 - p.y / size.y * 2.0, 0.0, 1.0);
    v_color = color;
}
"""
_VS_POLY = """
#version 330
uniform vec2 size;
in vec2 pos;
void main() { gl_Position = vec4(pos.x / size.x * 2.0 - 1.0, 1.0 - pos.y / size.y * 2.0, 0.0, 1.0); }
"""
_FS_FLAT = """
#version 330
uniform vec4 color;
out vec4 f;
void main() { f = color; }
"""
_FS_VCOLOR = """
#version 330
in vec4 v_color;
out vec4 f;
void main() { f = v_color; }
"""
_VS_TEX = """
#version 330
uniform vec2 size;
uniform vec4 dst;                // target rectangle x0, y0, x1, y1 in pixels, top-left origin
in vec2 pos;                     // unit quad; v = 0 is the top row of the uploaded image
out vec2 uv;
void main() {
    vec2 p = mix(dst.xy, dst.zw, pos);
    uv = pos;
    gl_Position = vec4(p.x / size.x * 2.0 - 1.0, 1.0 - p.y / size.y * 2.0, 0.0, 1.0);
}
"""
_FS_TEX = """
#version 330
uniform sampler2D tex;
in vec2 uv;
out vec4 f;
void main() { f = texture(tex, uv); }
"""


class GpuRenderer:
    def __init__(self, headless=False):
        self.headless = headless
        self.ctx = moderngl.create_standalone_context() if headless else moderngl.create_context()
        ctx = self.ctx
        ctx.enable(moderngl.BLEND)
        ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA
        self.p_rect = ctx.program(vertex_shader=_VS_RECT, fragment_shader=_FS_VCOLOR)
        self.p_poly = ctx.program(vertex_shader=_VS_POLY, fragment_shader=_FS_FLAT)
        self.p_tex = ctx.program(vertex_shader=_VS_TEX, fragment_shader=_FS_TEX)
        quad = np.array([0, 0, 1, 0, 0, 1, 1, 1], "f4")
        self.quad = ctx.buffer(quad.tobytes())
        self.inst = ctx.buffer(reserve=8 * 4 * 512, dynamic=True)       # grows when needed
        self.poly = ctx.buffer(reserve=2 * 4 * 4096, dynamic=True)
        self._vao_rect()
        self.vao_poly = ctx.vertex_array(self.p_poly, [(self.poly, "2f", "pos")])
        self.vao_tex = ctx.vertex_array(self.p_tex, [(self.quad, "2f", "pos")])
        self.tex = {}                     # name -> (texture, size)
        self.upload_count = {}
        self.fbo = None
        self.size = (0, 0)
        self.info = f"{ctx.info['GL_RENDERER']} (OpenGL {ctx.version_code // 100}.{ctx.version_code % 100 // 10})"

    def _vao_rect(self):
        self.vao_rect = self.ctx.vertex_array(self.p_rect, [(self.quad, "2f", "corner"),
                                                            (self.inst, "4f 4f/i", "rect", "color")])

    # ------------------------------------------------------------ frame
    def begin(self, size, clear):
        self.size = size
        if self.headless:
            if self.fbo is None or self.fbo.size != size:
                if self.fbo:
                    self.fbo.release()
                self.fbo = self.ctx.simple_framebuffer(size)
            self.fbo.use()
        else:
            self.ctx.screen.use()
        self.ctx.viewport = (0, 0, size[0], size[1])
        self.ctx.clear(*(c / 255 for c in clear), 1.0)
        for p in (self.p_rect, self.p_poly, self.p_tex):
            p["size"].value = size

    def upload(self, name, surf):
        """Copy a pygame surface into texture `name` (re-created when the size changes)."""
        w, h = surf.get_size()
        tex, sz = self.tex.get(name, (None, None))
        if tex is None or sz != (w, h):
            if tex:
                tex.release()
            tex = self.ctx.texture((w, h), 4)
            tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self.tex[name] = (tex, (w, h))
        tex.write(pygame.image.tobytes(surf, "RGBA"))
        self.upload_count[name] = self.upload_count.get(name, 0) + 1     # tests check this stays low

    def draw_texture(self, name, rect=None):
        """Draw texture `name` over the whole window, or into rect (pygame.Rect / x, y, w, h)."""
        if name in self.tex:
            x, y, w, h = rect if rect is not None else (0, 0, *self.size)
            self.p_tex["dst"].value = (x, y, x + w, y + h)
            self.tex[name][0].use(0)
            self.vao_tex.render(moderngl.TRIANGLE_STRIP)
            self.uploads_drawn = getattr(self, "uploads_drawn", 0) + 1

    def rects(self, data):
        """data: float32 array (n, 8): x0, y0, x1, y1, r, g, b, a (colour 0..1)."""
        n = len(data)
        if not n:
            return
        raw = np.ascontiguousarray(data, "f4").tobytes()
        if len(raw) > self.inst.size:
            self.inst.release()
            self.inst = self.ctx.buffer(reserve=len(raw) * 2, dynamic=True)
            self._vao_rect()
        self.inst.write(raw)
        self.vao_rect.render(moderngl.TRIANGLE_STRIP, instances=n)

    def shape(self, pts, color, mode):
        """pts: float32 (n, 2) pixel coordinates; mode: moderngl.TRIANGLE_STRIP / LINE_STRIP."""
        raw = np.ascontiguousarray(pts, "f4").tobytes()
        if len(raw) > self.poly.size:
            self.poly.release()
            self.poly = self.ctx.buffer(reserve=len(raw) * 2, dynamic=True)
            self.vao_poly = self.ctx.vertex_array(self.p_poly, [(self.poly, "2f", "pos")])
        self.poly.write(raw)
        self.p_poly["color"].value = tuple(c / 255 for c in color[:3]) + ((color[3] / 255) if len(color) > 3 else 1.0,)
        self.vao_poly.render(mode, vertices=len(pts))

    def present(self, screen=None):
        if self.headless:                 # tests: copy the GPU picture into the (dummy) pygame display
            img = pygame.image.frombytes(self.fbo.read(components=3), self.size, "RGB", True)
            screen.blit(img, (0, 0))
        pygame.display.flip()

    def release(self):
        try:
            for tex, _ in self.tex.values():
                tex.release()
            self.ctx.release()
        except Exception:
            pass
