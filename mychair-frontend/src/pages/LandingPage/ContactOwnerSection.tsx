import React from 'react';
import { MessageCircle } from 'lucide-react';

export const ContactOwnerSection: React.FC = () => {
  return (
    <section id="contact-owner" className="py-12 md:py-16 bg-slate-50 border-t border-slate-100">
      <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8">
        <div className="bg-white rounded-3xl p-6 sm:p-10 border border-slate-200/80 shadow-sm flex flex-col md:flex-row md:items-center md:justify-between gap-6 md:gap-8">
          <div className="space-y-2.5 max-w-xl">
            <h2 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900">
              Interested in MyChair?
            </h2>
            <p className="text-slate-600 text-sm sm:text-base leading-relaxed">
              Have questions or want to know more about MyChair? Connect directly with us on WhatsApp.
            </p>
            <div className="pt-1 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
              <span className="font-semibold text-slate-900">
                Suraj Malviya – Owner of MyChair
              </span>
              <span className="text-slate-500">WhatsApp: +91 92852 58269</span>
            </div>
          </div>

          <div className="shrink-0">
            <a
              href="https://wa.me/919285258269"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center justify-center gap-2.5 bg-green-600 hover:bg-green-700 text-white font-semibold text-sm sm:text-base px-6 py-3.5 rounded-full shadow-sm hover:shadow transition-all w-full sm:w-auto"
            >
              <MessageCircle className="w-5 h-5" />
              <span>Chat with us on WhatsApp</span>
            </a>
          </div>
        </div>
      </div>
    </section>
  );
};
