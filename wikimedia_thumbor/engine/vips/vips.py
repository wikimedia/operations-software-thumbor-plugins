#!/usr/bin/python

# thumbor imaging service
# https://github.com/thumbor/thumbor/wiki

# Licensed under the MIT license:
# http://www.opensource.org/licenses/mit-license
# Copyright (c) 2011 globo.com timehome@corp.globo.com
# Copyright (c) 2015 Wikimedia Foundation

# VIPS engine

import json
import os
import shutil
from tempfile import mkdtemp

from wikimedia_thumbor.engine import BaseWikimediaEngine, CommandError
from wikimedia_thumbor.shell_runner import ShellRunner  # noqa

BaseWikimediaEngine.add_format("image/tiff", ".tiff", lambda buffer: buffer[:7] in (b"II*\x00", "MM\x00*"))


class Engine(BaseWikimediaEngine):
    def should_run(self, buffer):
        self.context.vips = {}

        command = ["-ImageSize", "-j"]

        if hasattr(self.context, "wikimedia_original_file"):
            stdout = Engine.exiftool.command(pre=command, context=self.context, input_temp_file=self.context.wikimedia_original_file)
        else:
            stdout = Engine.exiftool.command(pre=command, context=self.context, buffer=buffer)

        # index with 0 because we're reading a single file
        exif_dict = json.loads(stdout.decode("utf-8"))[0]
        size = exif_dict["ImageSize"].split("x")

        self.context.vips["width"] = int(size[0])
        self.context.vips["height"] = int(size[1])

        pixels = self.context.vips["width"] * self.context.vips["height"]

        if self.context.config.VIPS_ENGINE_MIN_PIXELS is None:
            return True  # pragma: no cover
        else:
            if pixels > self.context.config.VIPS_ENGINE_MIN_PIXELS:
                return True

        return False

    def create_image(self, buffer):
        # If there is no extension in the request, it means that we
        # are serving a cached result. In which case no VIPS processing
        # is required.
        if not hasattr(self.context.request, "extension"):
            return super().create_image(buffer)

        # We thumbnail to roughly twice the size we need, then the rest of the resizing
        # is done by Imagemagick.
        target_width = 2 * self.context.request.width

        # T218272: If the original isn't larger than the target, VIPS has nothing to do.
        # Don't bother running the command and just let ImageMagick handle it.
        if self.context.vips["width"] <= target_width:
            return super().create_image(buffer)

        result = self.thumbnail(buffer, target_width)

        return super().create_image(result)

    def thumbnail(self, buffer, target_width):
        self.debug("[VIPS] Thumbnailing with command")
        self.prepare_source(buffer)

        try:
            source = "%s[page=%d]" % (self.source, self.context.request.page - 1)
        except AttributeError:
            source = self.source

        output_args = ""

        for i in range(3):
            try:
                return self.thumbnail_for_page(source, target_width, output_args)
            except CommandError as e:
                if "does not contain page" in e.args[2].decode("utf-8"):
                    # The page is probably out of bounds, try again without
                    # specifying a page
                    source = self.source
                elif "profile" in e.args[2].decode("utf-8") and "vips2png: unable to write" in e.args[2].decode("utf-8"):
                    # libpng doesn't want to write files with ICC profiles
                    # that it doesn't like. Force those images to use TinyRGB
                    self.debug("[VIPS] Forcing TinyRGB profile")
                    output_args = f"[profile={self.context.config.EXIF_TINYRGB_PATH}]"
                elif i >= 1:
                    # Tried at least twice, but failed and we're out of ideas
                    self.cleanup_source()
                    raise e

    def thumbnail_for_page(self, source, target_width, output_args=""):
        temp_dir = mkdtemp()
        destination = os.path.join(temp_dir, "vips_result.png")

        # thumbnail fits the image in a width x height box, height defaults to width.
        # Use VIPS_MAX_COORD as height so that only the width constrains the result.
        command = [
            self.context.config.VIPS_PATH,
            "thumbnail",
            source,
            destination + output_args,
            "%d" % target_width,
            "--height",
            "10000000",
            "--no-rotate",
        ]

        try:
            self.command(command, clean_on_error=False)
        except CommandError as e:
            ShellRunner.rm_f(destination)
            shutil.rmtree(temp_dir, True)
            raise e

        with open(destination, "rb") as f:
            result = f.read()

        self.cleanup_source()
        ShellRunner.rm_f(destination)
        shutil.rmtree(temp_dir, True)

        return result
