"""Exercise the actual Docling serializer's picture-child conservation policy.

This is not a layout model test; it reproduces the structured shape observed
in the failed advanced fixture. Never relabel or mutate the original document.
"""
import unittest

from docling_core.types.doc import DoclingDocument, DocItemLabel


class PictureTextSerializationTest(unittest.TestCase):
    def test_picture_child_preserved_once_in_document_order(self):
        doc = DoclingDocument(name="picture-child-fixture")
        doc.add_text(label=DocItemLabel.TEXT, text="Before visual")
        picture = doc.add_picture()
        doc.add_text(label=DocItemLabel.TEXT, text="Embedded source text", parent=picture)
        doc.add_text(label=DocItemLabel.TEXT, text="After visual")
        original = doc.model_dump(mode="json")
        default = doc.export_to_markdown()
        retained = doc.export_to_markdown(traverse_pictures=True)
        self.assertNotIn("Embedded source text", default)
        self.assertEqual(retained.count("Embedded source text"), 1)
        self.assertEqual(retained.count("Before visual"), 1)
        self.assertEqual(retained.count("After visual"), 1)
        self.assertLess(retained.index("Before visual"), retained.index("Embedded source text"))
        self.assertLess(retained.index("Embedded source text"), retained.index("After visual"))
        self.assertEqual(doc.model_dump(mode="json"), original)

    def test_empty_picture_not_fabricated_as_text(self):
        doc = DoclingDocument(name="empty-picture-fixture")
        doc.add_picture()
        self.assertEqual(doc.export_to_markdown(traverse_pictures=True), doc.export_to_markdown())


if __name__ == "__main__":
    unittest.main()
