import unittest

from PIL import Image

from skills.pixsembly.scripts.pixsembly.transparency import remove_edge_background


class TransparencyTests(unittest.TestCase):
    def test_only_edge_connected_background_is_removed(self) -> None:
        image = Image.new("RGBA", (7, 7), (255, 255, 255, 255))
        pixels = image.load()
        for y in range(2, 5):
            for x in range(2, 5):
                pixels[x, y] = (255, 255, 255, 255)
        pixels[3, 3] = (255, 255, 255, 255)
        pixels[2, 2] = (40, 80, 180, 255)
        pixels[4, 4] = (255, 255, 255, 255)

        result = remove_edge_background(image, tolerance=0)

        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((3, 3))[3], 0)
        self.assertEqual(result.getpixel((2, 2))[3], 255)

    def test_white_highlight_inside_subject_is_preserved(self) -> None:
        image = Image.new("RGBA", (5, 5), (0, 255, 0, 255))
        pixels = image.load()
        for y in range(1, 4):
            for x in range(1, 4):
                pixels[x, y] = (200, 30, 30, 255)
        pixels[2, 2] = (255, 255, 255, 255)

        result = remove_edge_background(image, background_color=(0, 255, 0), tolerance=0)

        self.assertEqual(result.getpixel((0, 0))[3], 0)
        self.assertEqual(result.getpixel((2, 2)), (255, 255, 255, 255))


if __name__ == "__main__":
    unittest.main()
