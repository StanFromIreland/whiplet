# Whiplet

A small, offline Python editor and interactive shell for iPhone and iPad.

Write a script, tap **Run** and see its output next to your code, or try ideas
in the REPL.

![Whiplet on an iPad, with a Python script on the left and its output on the
right](docs/images/simulator-ipad.png)

<p align="center">
  <img src="docs/images/simulator-iphone-output.png" width="30%"
       alt="A script and its output on an iPhone">
  <img src="docs/images/simulator-iphone-repl.png" width="30%"
       alt="Evaluating 10 ** 10 in the REPL on an iPhone">
  <img src="docs/images/simulator-iphone-editor.png" width="30%"
       alt="Editing on an iPhone with shortcut keys for Python punctuation">
</p>

## Features

It's a (largely) functioning Python code editor. It supports syntax highlighting,
autosave, find and replace, and keys for indenting and common punctuation which
are a little difficult to do on mobile devices.

It can also run your code, and save it to your Files. This provides an experience
similar to that on desktop, as open a file or a whole folder from the Files app,
including iCloud Drive, and edit it in place. Scripts can import modules from
the same folder. Scripts can import modules from the same folder.

It was designed for small screens, so its reasonably useable even on an iPhone,
although more practical on an iPad.

Whiplet covers the standard library and your own modules. It has no package
installer, and some modules don't work on iOS (see the
[Python documentation](https://docs.python.org/3/library/intro.html#mobile-availability)
for more information). Scripts can access the app's
files, any folder you open and the network, so only run code you trust.

## Try it!

Whiplet is an early preview for iOS and iPadOS 17 or later. It has been tested
on my devices, and it works well for me. It isn't on the App
Store, so you'll need to build it yourself.

On a Mac this is reasonably straighforeward with Xcode, an iOS Simulator runtime
and Python 3.15, you can just run `make ios`.

However, without a Mac, I discovered that this is unfortunetly much more difficult.
You use GitHub Actions which provides Mac runners to build the app:
- [iOS Simulator](.github/workflows/ios.yml) produces `Whiplet-simulator.zip`,
  which you can upload to [Appetize](https://appetize.io) and use in a browser.
- [Build iPhone and iPad IPA](.github/workflows/device.yml) produces an unsigned
  app that you sign and install on your own device. This will require either
  a paid developer subscription to upload it to TestFlight, or sideloading
  (which is quite messy).

## Development

The app is obviously Python, built with [BeeWare](https://beeware.org), with a
[CodeMirror](https://codemirror.net) editor. :-)

## License

[MIT](LICENSE). Bundled components keep their own licenses, listed in the
[native](src/whiplet/assets/native-licenses.txt) and
[editor](src/whiplet/assets/editor-licenses.txt) notices.
