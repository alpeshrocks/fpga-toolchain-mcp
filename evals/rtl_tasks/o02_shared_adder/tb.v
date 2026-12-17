`timescale 1ns / 1ps
module hidden_tb;
    reg         sel;
    reg  [15:0] a, b, c;
    wire [15:0] y;
    integer     errors = 0;
    integer     i;
    reg  [15:0] expected;
    reg  [31:0] state = 32'h1234_5678;

    select_add dut (.sel(sel), .a(a), .b(b), .c(c), .y(y));

    task step;
        begin
            state = state ^ (state << 13);
            state = state ^ (state >> 17);
            state = state ^ (state << 5);
        end
    endtask

    initial begin
        for (i = 0; i < 200; i = i + 1) begin
            step; a = state[15:0];
            step; b = state[15:0];
            step; c = state[15:0];
            sel = state[16];
            if (i == 0) begin a = 16'hFFFF; b = 16'h0001; c = 16'hFFFF; sel = 1'b1; end
            if (i == 1) begin a = 16'hFFFF; b = 16'h0001; c = 16'hFFFF; sel = 1'b0; end
            #1;
            expected = sel ? (a + b) : (a + c);
            if (y !== expected) begin
                $display("FAIL: sel=%b a=%h b=%h c=%h y=%h expected=%h at t=%0t", sel, a, b, c, y, expected, $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: select_add");
        $finish;
    end
endmodule
