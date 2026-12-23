======================================
hyperframe: Pure-Python HTTP/2 framing
======================================

.. image:: https://github.com/python-hyper/hyperframe/workflows/CI/badge.svg
    :target: https://github.com/python-hyper/hyperframe/actions
    :alt: Build Status
.. image:: https://readthedocs.org/projects/hyperframe/badge/?version=latest
    :target: https://python-hyper.org/projects/hyperframe/
    :alt: Documentation Status

.. image:: https://raw.github.com/python-hyper/documentation/master/source/logo/hyper-black-bg-white.png

This library contains the HTTP/2 framing code used primarily in the
`python-hyper/h2`_ project. It provides a pure-Python codebase that is capable
of encoding / decoding between HTTP/2 frames and binary data. It is intended to
be used as a library, and not as a standalone application.

The primary references are:

* `RFC 7540`_ - Hypertext Transfer Protocol Version 2

  - initial HTTP/2 specification, now obsoleted by RFC 9113

* `RFC 9113`_ - HTTP/2

  - updated version of RFC 7540, obsoleting it

* `RFC 8336`_ - The ORIGIN HTTP/2 Frame

  - adding new ORIGIN frame

* `RFC 9218`_ - Extensible Prioritization Scheme for HTTP

  - adding new PRIORITY_UPDATE frame and new NO_RFC7540_PRIORITIES setting

.. _RFC 7540: https://datatracker.ietf.org/doc/html/rfc7540
.. _RFC 9113: https://datatracker.ietf.org/doc/html/rfc9113
.. _RFC 8336: https://datatracker.ietf.org/doc/html/rfc8336
.. _RFC 9218: https://datatracker.ietf.org/doc/html/rfc9218

Documentation
=============

Documentation is available at https://python-hyper.org/projects/hyperframe/ .

Contributing
============

We welcome contributions from anyone! Unlike many other projects we are happy to
accept cosmetic contributions and small contributions, in addition to large
feature requests and changes.

Before you contribute (either by opening an issue or filing a pull request),
please `read the contribution guidelines`_.

.. _read the contribution guidelines: http://hyper.readthedocs.org/en/development/contributing.html

License
=======

This library is made available under the MIT License. For more details, see the
``LICENSE`` file in the repository.

Authors
=======

This library was created by Cory Benfield, is actively maintained by the
`python-hyper`_ team, with contributions from others.

.. _`python-hyper`: https://github.com/python-hyper
.. _`python-hyper/h2`: https://github.com/python-hyper/h2
